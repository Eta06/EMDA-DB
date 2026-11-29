"""Create a disposable TLS fixture for the packed recovery rehearsal."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import secrets
import socket
import ssl
import struct
import subprocess
import time

from emda_db import _decode_response, _sql_operation
from scripts.benchmarks.cold_wakes import server

ROWS_PER_TEAM = 1024
TEAMS = 4
UPDATE = "UPDATE tickets SET score=? WHERE id>=? AND id<?"


class ProbeClient:
    """Certificate-verified TLS 1.3 client for the Linux fixture."""

    def __init__(self, port, identity, token, ca_file):
        self.port = port
        self.identity = identity
        self.token = token
        self.tls = ssl.create_default_context(cafile=ca_file)
        self.tls.minimum_version = self.tls.maximum_version = ssl.TLSVersion.TLSv1_3

    def request(self, operation, statement, params):
        body = json.dumps(dict(version=1, project="bench", credential=self.identity,
                               token=self.token, operation=_sql_operation(operation, statement, params)),
                          separators=(",", ":")).encode()
        deadline = time.monotonic() + 10
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as tcp:
            tcp.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self.tls.wrap_socket(tcp, server_hostname="localhost") as stream:
                assert stream.version() == "TLSv1.3"
                stream.sendall(struct.pack("!I", len(body)) + body)
                return _decode_response(stream, deadline)

    def sql(self, statement, params=()):
        return self.request("sql", statement, params)

    def sql_read(self, statement, params=()):
        return self.request("sql_read", statement, params)

def fixture(binary, root):
    cert, key = root / "cert.pem", root / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                    "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", key, "-out", cert], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tokens = {identity: secrets.token_hex(32) for identity in ("admin", "reader")}
    token_path = root / "reader.token"
    fd = os.open(token_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as token_file:
        token_file.write(tokens["reader"])
    credentials = [dict(id=identity, role=role, expires_unix_seconds=4102444800,
                        token_sha256=hashlib.sha256(bytes.fromhex(tokens[identity])).hexdigest())
                   for identity, role in (("admin", "admin"), ("reader", "read"))]
    credentials[1]["scope"] = {"sql_tables": {"tickets": "read"}}
    data = root / "projects"
    data.mkdir(mode=0o700)
    config = root / "server.json"
    project = dict(id="bench", max_in_flight=8, data_log_bytes=1 << 20, sql_log_bytes=2 << 20,
                   max_live_keys_per_store=8192, credentials=credentials)
    settings = dict(bind="127.0.0.1:0", data_root=str(data), tls_cert=str(cert), tls_key=str(key),
                    require_hybrid_kex=False, timeout_ms=10000, max_connections=16,
                    projects=[project])
    config.write_text(json.dumps(settings))

    def connect(port, identity):
        return ProbeClient(port, identity, tokens[identity], cert)

    with server(binary, config) as (port, _):
        admin = connect(port, "admin")
        admin.sql("CREATE TABLE tickets (id INTEGER PRIMARY KEY, team INTEGER NOT NULL, "
                  "score INTEGER NOT NULL, active BOOLEAN NOT NULL)")
        for begin in range(0, ROWS_PER_TEAM * TEAMS, 64):
            rows = ",".join(f"({i},{i // ROWS_PER_TEAM},0,TRUE)" for i in range(begin, begin + 64))
            assert admin.sql("INSERT INTO tickets VALUES " + rows)["rows"] == 64
    project_dir = data / "bench" / "sql"
    projection_key = root / "projection.key"
    projection_key.write_bytes(secrets.token_bytes(32))
    projection_key.chmod(0o600)
    subprocess.run([binary, "prepare-packed-sql", project_dir, "tickets", projection_key],
                   check=True, stdout=subprocess.DEVNULL)
    project["packed_sql"] = dict(table="tickets", key_file=str(projection_key))
    config.write_text(json.dumps(settings))
    return config, connect, project_dir / "packed.scan"

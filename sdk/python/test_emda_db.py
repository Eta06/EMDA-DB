"""Integration test against the Rust service with its default hybrid TLS policy."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import selectors
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from emda_db import (
    Client, ConnectError, PartitionedProject, ResponseUnknownError, ServerError, ShardedKv,
    document_partition_index,
)


def ready_port(server):
    with selectors.DefaultSelector() as selector:
        selector.register(server.stdout, selectors.EVENT_READ)
        if not selector.select(5):
            raise AssertionError("server readiness timed out")
        ready = server.stdout.readline().strip()
    if not ready.startswith("READY 127.0.0.1:"):
        raise AssertionError(f"unexpected startup response: {ready!r}")
    return int(ready.rsplit(":", 1)[1])


class ClientTest(unittest.TestCase):
    def test_sql_fanout_bounds_pending_reads_and_keeps_partition_order(self):
        def layout():
            started = []
            gate = threading.Barrier(4, timeout=5)

            class Partition(Client):
                def __init__(self, index):
                    self._ip = "127.0.0.1"
                    self._port = 9000 + index
                    self._project = "app"
                    self.index = index

                def _request_until(self, operation, kv_layout, deadline):
                    started.append((self.index, deadline))
                    if self.index < 4:
                        gate.wait()
                    return {"columns": ["n"], "rows": [[self.index]]}

            return PartitionedProject([Partition(index) for index in range(6)]), started

        project, started = layout()
        results = project.sql_read_all("SELECT n")
        self.assertEqual([result["rows"] for result in results], [[[n]] for n in range(6)])
        self.assertEqual(len({deadline for _, deadline in started}), 1)

        project, started = layout()
        with self.assertRaisesRegex(ValueError, "response limit"):
            project.sql_read_all("SELECT n", max_response_bytes=2)
        self.assertCountEqual([index for index, _ in started], range(4))

    def test_sharded_kv_survives_a_shard_loss_and_rejects_a_changed_layout(self):
        default_binary = Path(__file__).resolve().parents[2] / "target/debug/emda-server"
        binary = os.environ.get("EMDA_SERVER", default_binary)
        with tempfile.TemporaryDirectory(prefix="emda-shard-") as scratch, ExitStack() as processes:
            root = Path(scratch)
            cert, key = root / "cert.pem", root / "key.pem"
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                "-addext", "basicConstraints=critical,CA:FALSE", "-keyout", key, "-out", cert,
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            token = "01" * 32
            layout = "partition-1"

            def config(index, shard):
                directory = root / str(index)
                directory.mkdir(mode=0o700, exist_ok=True)
                project = {
                    "id": "app", "max_in_flight": 4, "max_live_keys_per_store": 128,
                    "data_log_bytes": 65536, "sql_log_bytes": 65536,
                    "credentials": [{"id": "operator", "role": "admin",
                                     "expires_unix_seconds": 4102444800,
                                     "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}],
                }
                if shard is not None:
                    project["kv_shard"] = shard
                path = root / f"server-{index}.json"
                path.write_text(json.dumps({
                    "bind": "127.0.0.1:0", "data_root": str(directory), "tls_cert": str(cert),
                    "tls_key": str(key), "max_connections": 8, "timeout_ms": 3000, "projects": [project],
                }))
                return path

            def stop(process):
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                process.stdout.close()

            def start(index):
                shard = {"layout": layout, "index": index, "count": 2}
                process = subprocess.Popen([binary, config(index, shard)], stdout=subprocess.PIPE, text=True)
                processes.callback(stop, process)
                client = Client(host="127.0.0.1", port=ready_port(process), server_name="localhost",
                                project="app", credential="operator", token=token, ca_file=cert)
                self.assertEqual(client.project_status()["kv_shard"], shard)
                return process, client

            first, alpha = start(0)
            _, beta = start(1)
            route = ShardedKv(layout, [alpha, beta])
            route.kv_put("alpha", b"first")
            route.kv_put("çığ", b"second")
            self.assertEqual(alpha.kv_get("alpha", kv_layout=layout), b"first")
            self.assertEqual(beta.kv_get("çığ", kv_layout=layout), b"second")
            with self.assertRaisesRegex(ServerError, "^wrong_shard$"):
                beta.kv_put("alpha", b"must never commit", kv_layout=layout)
            with self.assertRaisesRegex(ServerError, "^wrong_shard$"):
                alpha.kv_get("alpha", kv_layout="other-layout")
            with self.assertRaisesRegex(ServerError, "^wrong_shard$"):
                alpha.kv_get("alpha")
            with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                alpha.sql("SELECT 1")
            first.kill()
            first.wait(timeout=5)
            with self.assertRaises(ConnectError):
                route.kv_get("alpha")
            route.kv_put("çığ", b"healthy")
            self.assertEqual(route.kv_get("çığ"), b"healthy")

            for shard in ({"layout": layout, "index": 1, "count": 2}, None):
                stopped = subprocess.run([binary, config(0, shard)], capture_output=True,
                                         text=True, timeout=5)
                self.assertNotEqual(stopped.returncode, 0)
                self.assertIn("KV shard", stopped.stderr)

            _, recovered = start(0)
            route = ShardedKv(layout, [recovered, beta])
            self.assertEqual(route.kv_get("alpha"), b"first")
            route.kv_delete("alpha")
            self.assertIsNone(route.kv_get("alpha"))
            self.assertEqual(route.kv_get("çığ"), b"healthy")

    def test_all_models_and_peer_checks(self):
        with tempfile.TemporaryDirectory(prefix="emda-python-") as scratch:
            root = Path(scratch)
            data_root = root / "projects"
            data_root.mkdir(mode=0o700)
            tls_config = root / "tls.cnf"
            tls_config.write_text(
                "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=extensions\n"
                "[dn]\nCN=localhost\n[extensions]\nsubjectAltName=DNS:localhost\n"
                "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                "extendedKeyUsage=serverAuth\n"
            )
            cert = root / "cert.pem"
            key = root / "key.pem"
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-config", tls_config, "-keyout", key, "-out", cert,
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            token = "01" * 32
            config = root / "server.json"
            other_token = "04" * 32
            def project(id, secret):
                return {
                    "id": id, "max_in_flight": 4, "max_live_keys_per_store": 128,
                    "data_log_bytes": 65536, "sql_log_bytes": 65536, "credentials": [{
                        "id": "operator", "role": "admin", "expires_unix_seconds": 4102444800,
                        "token_sha256": hashlib.sha256(bytes.fromhex(secret)).hexdigest(),
                    }],
                }
            config.write_text(json.dumps({
                "bind": "127.0.0.1:0", "data_root": str(data_root),
                "tls_cert": str(cert), "tls_key": str(key),
                "max_connections": 8, "timeout_ms": 3000,
                "projects": [project("app", token), project("app-other", other_token)],
            }))
            default_binary = Path(__file__).resolve().parents[2] / "target/debug/emda-server"
            binary = os.environ.get("EMDA_SERVER", default_binary)
            with subprocess.Popen([binary, config], stdout=subprocess.PIPE, text=True) as server:
                try:
                    options = {
                        "host": "127.0.0.1", "port": ready_port(server),
                        "server_name": "localhost", "project": "app",
                        "credential": "operator", "ca_file": cert, "token": token,
                    }
                    client = Client(**options)
                    self.assertEqual(client.project_status()["storage"], "open")
                    self.assertIsNone(client.kv_get("key"))
                    client.kv_put("key", b"\x00\xff")
                    self.assertGreater(client.project_usage()["data"]["records_file_bytes"], 0)
                    self.assertEqual(client.kv_get("key"), b"\x00\xff")
                    client.kv_delete("key")
                    self.assertIsNone(client.kv_get("key"))
                    client.document_create("people", {"fields": []})
                    client.document_insert("people", "1", {"name": "Emir"})
                    self.assertEqual(client.document_get("people", "1"), {"name": "Emir"})
                    client.document_replace("people", "1", {"name": "Pınar"})
                    self.assertEqual(client.document_get("people", "1"), {"name": "Pınar"})
                    client.document_delete("people", "1")
                    self.assertIsNone(client.document_get("people", "1"))
                    client.sql("CREATE TABLE sample (id INT PRIMARY KEY, n INT, score REAL)")
                    client.sql("INSERT INTO sample VALUES (?, ?, ?)", [1, -(1 << 63), 0.25])
                    self.assertEqual(client.sql("SELECT n, score FROM sample")["rows"],
                                     [[-(1 << 63), 0.25]])
                    other = Client(**(options | {"project": "app-other", "token": other_token}))
                    other.document_create("people", {"fields": []})
                    other.sql("CREATE TABLE sample (id INT PRIMARY KEY, n INT, score REAL)")
                    other.sql("INSERT INTO sample VALUES (1, 42, 0.5)")
                    partitioned = PartitionedProject([client, other])
                    id = "İpek/∞"
                    placement = document_partition_index("people", id, 2)
                    partitioned.document_insert("people", id, {"name": id})
                    self.assertEqual([client, other][placement].document_get("people", id), {"name": id})
                    self.assertIsNone([client, other][1-placement].document_get("people", id))
                    self.assertEqual(partitioned.document_get_many("people", [id, "missing"]), [{"name": id}, None])
                    with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                        partitioned.sql_read_all("DELETE FROM sample")
                    self.assertEqual([result["rows"] for result in partitioned.sql_read_all("SELECT n FROM sample")],
                                     [[[-(1 << 63)]], [[42]]])
                    with self.assertRaises(ValueError):
                        partitioned.sql_read_all("SELECT n FROM sample", max_response_bytes=2)
                    with self.assertRaises(ValueError):
                        client.sql("SELECT ?", [1 << 63])
                    with self.assertRaisesRegex(ServerError, "^unauthorized$"):
                        Client(**(options | {"token": "02" * 32})).project_status()
                    with self.assertRaises(ConnectError):
                        Client(**(options | {"server_name": "wrong.example"})).project_status()
                    self.check_session_frames(options, other_token)
                    with client.open_session() as session:
                        with self.assertRaisesRegex(ServerError, "^limit$"):
                            session.request({"op": "sql_read", "statement": "SELECT ?", "params": [0] * 257})
                        self.assertIsNone(session.kv_get("after-parameter-limit"))
                    with client.open_session() as session:
                        session.kv_put("python-session", b"saved")
                        self.assertEqual(session.kv_get("python-session"), b"saved")
                        with self.assertRaises(ValueError):
                            session.kv_get("python-session", kv_layout="INVALID")
                        self.assertEqual(session.kv_get("python-session"), b"saved")
                        self.assertEqual(session._stream.recv(1), b"")
                        with self.assertRaises(ResponseUnknownError):
                            session.kv_put("python-session", b"must not retry")
                        with self.assertRaises(ConnectError):
                            session.kv_get("python-session")
                    self.assertEqual(client.kv_get("python-session"), b"saved")
                    self.check_harbor_ingress(root, binary, key, config, options)
                finally:
                    server.terminate()
                    try:
                        server.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()

    def check_session_frames(self, options, other_token):
        context = Client(**options)._tls
        context.set_alpn_protocols(["emda-session-v1"])

        def receive(stream, size):
            data = bytearray()
            while len(data) < size:
                part = stream.recv(size - len(data))
                self.assertTrue(part, "response closed before the declared frame length")
                data.extend(part)
            return data

        def response(stream):
            (length,) = struct.unpack("!I", receive(stream, 4))
            return json.loads(receive(stream, length))

        def send(stream, project, token, **operation):
            body = json.dumps(dict(version=1, project=project, token=token,
                                   credential=options["credential"], operation=operation)).encode()
            stream.sendall(struct.pack("!I", len(body)) + body)
            return response(stream)

        def connect():
            with socket.create_connection((options["host"], options["port"]), timeout=3) as tcp:
                stream = context.wrap_socket(tcp, server_hostname=options["server_name"])
            self.assertEqual(stream.selected_alpn_protocol(), "emda-session-v1")
            return stream

        with connect() as stream:
            token = options["token"]
            self.assertTrue(send(stream, "app", token, op="kv_put", key="session", value_hex="a1")["ok"])
            self.assertEqual(send(stream, "app-other", token, op="kv_get", key="session")["error"],
                             "unauthorized")
            self.assertIsNone(send(stream, "app-other", other_token, op="kv_get", key="session")["result"])
            self.assertEqual(send(stream, "app", token, op="kv_get", key="session")["result"], "a1")
            stream.sendall(struct.pack("!I", 256 * 1024 + 1))
            self.assertEqual(response(stream)["error"], "limit")
            self.assertEqual(stream.recv(1), b"")
        with connect() as stream:
            self.assertEqual(send(stream, "app", token, op="kv_get", key="session")["result"], "a1")
            self.assertEqual(stream.recv(1), b"")

    def check_harbor_ingress(self, root, binary, key, worker_config, options):
        deploy = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
        sys.path.insert(0, str(deploy))
        try:
            from route import Route, Server
        finally:
            sys.path.remove(str(deploy))

        wake_calls = []

        class Project:
            def operate(self, action, worker):
                if action != "ensure" or worker != "test-worker":
                    raise AssertionError("unexpected worker action")
                wake_calls.append(worker)
                return {"host": options["host"]}

        def healthy(endpoint, timeout):
            self.assertEqual(endpoint, (options["host"], options["port"]))
            return Client(**(options | {"timeout": timeout})).project_status()["storage"] == "open"

        route = Route(Project(), {
            "preferred_worker": "test-worker", "port": options["port"], "max_connections": 2,
            "connection_seconds": 5, "ready_timeout_seconds": 5, "idle_seconds": None,
        }, healthy)
        address = root / "route.sock"
        credential_file = root / "credentials.json"
        app = json.loads(worker_config.read_text())["projects"][0]["credentials"]
        expired = {"id": "expired", "role": "admin", "expires_unix_seconds": 1,
                   "token_sha256": hashlib.sha256(bytes.fromhex("03" * 32)).hexdigest()}
        other = {"id": "other-admin", "role": "admin", "expires_unix_seconds": 4102444800,
                 "token_sha256": hashlib.sha256(bytes.fromhex("04" * 32)).hexdigest()}
        policy = {"projects": [{"id": "app", "credentials": app + [expired]},
                               {"id": "other", "credentials": [other]}]}
        credential_file.write_text(json.dumps(policy))
        ingress_config = root / "ingress.json"
        ingress_config.write_text(json.dumps({
            "bind": "127.0.0.1:0", "tls_cert": str(options["ca_file"]), "tls_key": str(key),
            "max_connections": 8, "timeout_ms": 3000, "credentials_poll_ms": 100,
            "credentials_file": str(credential_file), "projects": [
                {"id": project, "socket": str(path), "server_name": options["server_name"],
                 "ca_file": str(options["ca_file"]), "max_in_flight": 1}
                for project, path in [("app", address), ("other", root / "offline.sock")]
            ],
        }))
        with Server(str(address), route) as proxy, subprocess.Popen(
            [binary, "harbor-ingress", ingress_config], stdout=subprocess.PIPE, text=True,
        ) as ingress:
            thread = threading.Thread(target=proxy.serve_forever)
            thread.start()
            try:
                remote = options | {"port": ready_port(ingress)}
                with Client(**remote).open_session():
                    self.assertEqual(wake_calls, [])
                with Client(**(remote | {"token": "02" * 32})).open_session() as denied:
                    with self.assertRaisesRegex(ServerError, "^unauthorized$"):
                        denied.project_status()
                self.assertEqual(wake_calls, [])
                for overrides in [
                    {"token": "02" * 32},
                    {"credential": "expired", "token": "03" * 32},
                    {"credential": "other-admin", "token": "04" * 32},
                    {"project": "missing"},
                ]:
                    with self.assertRaisesRegex(ServerError, "^unauthorized$"):
                        Client(**(remote | overrides)).project_status()
                other_client = Client(**(remote | {"project": "other", "credential": "other-admin",
                                                   "token": "04" * 32}))
                with self.assertRaisesRegex(ServerError, "^unavailable$"):
                    other_client.project_status()
                self.assertEqual(wake_calls, [])
                client = Client(**remote)
                with self.assertRaisesRegex(ServerError, "^unauthorized$"):
                    Client(**(remote | {"credential": "other-admin", "token": "04" * 32})).document_get("people", "1")
                self.check_unknown_outcome(root / "offline.sock", other_client, client,
                                           options["ca_file"], key)
                with client.open_session() as session:
                    with self.assertRaisesRegex(ServerError, "^limit$"):
                        session.request({"op": "sql_read", "statement": "SELECT ?", "params": [0] * 257})
                    self.assertIsNone(session.kv_get("after-parameter-limit"))
                with client.open_session() as session:
                    session.kv_put("routed", b"\xca\xfe")
                    # max_in_flight=1; an idle session must not retain a permit.
                    self.assertEqual(client.kv_get("routed"), b"\xca\xfe")
                    self.assertEqual(session.kv_get("routed"), b"\xca\xfe")
                self.assertEqual(client.kv_get("routed"), b"\xca\xfe")
                self.assertEqual(wake_calls, ["test-worker"])
                credential_file.unlink()
                deadline = time.monotonic() + 3
                while True:
                    try:
                        client.project_status()
                    except ServerError as error:
                        self.assertEqual(str(error), "unauthorized")
                        break
                    self.assertLess(time.monotonic(), deadline, "ingress did not disable the missing policy")
                    time.sleep(0.05)
                replacement = root / "credentials.next"
                replacement.write_text(json.dumps(policy))
                replacement.replace(credential_file)
                deadline = time.monotonic() + 3
                while True:
                    try:
                        self.assertEqual(client.kv_get("routed"), b"\xca\xfe")
                        break
                    except ServerError as error:
                        self.assertEqual(str(error), "unauthorized")
                    self.assertLess(time.monotonic(), deadline, "ingress did not reload the restored policy")
                    time.sleep(0.05)
            finally:
                proxy.shutdown()
                thread.join()
                ingress.terminate()
                ingress.wait(timeout=5)
        self.assertEqual(Client(**options).kv_get("routed"), b"\xca\xfe")

    def check_unknown_outcome(self, address, client, neighbor, cert, key):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
        context.set_groups("X25519MLKEM768")
        context.set_ciphersuites("TLS_AES_256_GCM_SHA384")
        context.load_cert_chain(cert, key)
        # Do not send TLS 1.3 tickets after the handshake. The client closes
        # immediately on missing ALPN, so a late ticket write can race the
        # close and raise EPIPE on the server's first SSL_read on Linux.
        context.num_tickets = 0
        # A valid TLS endpoint without session ALPN must see no request.
        with socket.socket() as plain:
            plain.bind(("127.0.0.1", 0))
            plain.listen()
            plain.settimeout(5)

            def no_alpn():
                with plain.accept()[0] as peer:
                    peer.settimeout(3)
                    with context.wrap_socket(peer, server_side=True) as tls:
                        return tls.recv(1)

            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(no_alpn)
                with self.assertRaisesRegex(ConnectError, "did not negotiate"):
                    Client(host="127.0.0.1", port=plain.getsockname()[1],
                           project="app", credential="admin", token="01" * 32,
                           ca_file=cert, server_name="localhost").open_session()
                self.assertEqual(result.result(timeout=5), b"")
        received = []
        in_flight = threading.Event()
        release = threading.Event()
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(address))
            listener.listen()
            listener.settimeout(5)

            def drop_response():
                with listener.accept()[0] as peer:
                    peer.settimeout(3)
                    with context.wrap_socket(peer, server_side=True) as tls, tls.makefile("rb") as frame:
                        length, = struct.unpack("!I", frame.read(4))
                        received.append(json.loads(frame.read(length)))
                        in_flight.set()
                        release.wait(3)

            thread = threading.Thread(target=drop_response)
            thread.start()
            try:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    first = executor.submit(client.kv_put, "ambiguous", b"data")
                    try:
                        self.assertTrue(in_flight.wait(2))
                        with self.assertRaisesRegex(ServerError, "^busy$"):
                            client.project_status()
                        self.assertEqual(neighbor.project_status()["storage"], "open")
                    finally:
                        release.set()
                    with self.assertRaisesRegex(ServerError, "^outcome_unknown$"):
                        first.result(timeout=4)
            finally:
                thread.join(6)
            self.assertEqual([request["operation"] for request in received], [
                {"op": "kv_put", "key": "ambiguous", "value_hex": "64617461"},
            ])

    def test_ordinary_and_economy_documents_idle_wake_reclaim_and_restart(self):
        """Verify ordinary and economy_documents stores across idle close, concurrent wake, grant-0 reclaim, and restart."""
        default_binary = Path(__file__).resolve().parents[2] / "target/debug/emda-server"
        binary = os.environ.get("EMDA_SERVER", default_binary)
        with tempfile.TemporaryDirectory(prefix="emda-economy-e2e-") as scratch, ExitStack() as processes:
            root = Path(scratch)
            data_root = root / "projects"
            data_root.mkdir(mode=0o700)
            tls_config = root / "tls.cnf"
            tls_config.write_text(
                "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=extensions\n"
                "[dn]\nCN=localhost\n[extensions]\nsubjectAltName=DNS:localhost\n"
                "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                "extendedKeyUsage=serverAuth\n"
            )
            cert = root / "cert.pem"
            key = root / "key.pem"
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-config", tls_config, "-keyout", key, "-out", cert,
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

            tokens = {
                ("ordinary", "operator"): "11" * 32,
                ("ordinary", "scoped"): "12" * 32,
                ("ordinary-other", "operator"): "21" * 32,
                ("economy", "operator"): "31" * 32,
                ("economy", "scoped"): "32" * 32,
            }

            def cred(id, role, secret, scope=None):
                entry = {
                    "id": id,
                    "role": role,
                    "expires_unix_seconds": 4102444800,
                    "token_sha256": hashlib.sha256(bytes.fromhex(secret)).hexdigest(),
                }
                if scope is not None:
                    entry["scope"] = scope
                return entry

            ordinary_scope = {
                "kv_prefixes": {"allowed/": "write"},
                "document_collections": {"items": "write"},
                "sql_tables": {"public_rows": "write", "tenant_rows": "write"},
                "sql_row_filters": {
                    "tenant_rows": {"column": "tenant", "equals": "t1", "allow_writes": True},
                },
            }
            economy_scope = {
                "kv_prefixes": {"allowed/": "write"},
                "document_collections": {"items": "write"},
            }
            config_path = root / "server.json"
            config_path.write_text(json.dumps({
                "bind": "127.0.0.1:0",
                "data_root": str(data_root),
                "tls_cert": str(cert),
                "tls_key": str(key),
                "max_connections": 32,
                "max_concurrent_wakes": 4,
                "max_queued_wakes": 8,
                "timeout_ms": 5000,
                "projects": [
                    {
                        "id": "ordinary",
                        "max_in_flight": 16,
                        "idle_timeout_ms": 1000,
                        "max_live_keys_per_store": 256,
                        "data_log_bytes": 65536,
                        "sql_log_bytes": 65536,
                        "credentials": [
                            cred("operator", "admin", tokens[("ordinary", "operator")]),
                            cred("scoped", "write", tokens[("ordinary", "scoped")], ordinary_scope),
                        ],
                    },
                    {
                        "id": "ordinary-other",
                        "max_in_flight": 16,
                        "idle_timeout_ms": 1000,
                        "max_live_keys_per_store": 256,
                        "data_log_bytes": 65536,
                        "sql_log_bytes": 65536,
                        "credentials": [
                            cred("operator", "admin", tokens[("ordinary-other", "operator")]),
                        ],
                    },
                    {
                        "id": "economy",
                        "max_in_flight": 16,
                        "idle_timeout_ms": 1000,
                        "max_live_keys_per_store": 512,
                        "data_log_bytes": 65536,
                        "sql_log_bytes": 65536,
                        "economy_data_bytes": 16 * 1024 * 1024,
                        "economy_documents": True,
                        "credentials": [
                            cred("operator", "admin", tokens[("economy", "operator")]),
                            cred("scoped", "write", tokens[("economy", "scoped")], economy_scope),
                        ],
                    },
                ],
            }))

            def stop_process(process):
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                if process.stdout is not None:
                    process.stdout.close()

            def start_server():
                process = subprocess.Popen(
                    [binary, config_path], stdout=subprocess.PIPE, text=True,
                )
                processes.callback(stop_process, process)
                return process, ready_port(process)

            def make_client(port, project, credential="operator", timeout=5):
                return Client(
                    host="127.0.0.1",
                    port=port,
                    server_name="localhost",
                    project=project,
                    credential=credential,
                    token=tokens[(project, credential)],
                    ca_file=cert,
                    timeout=timeout,
                )

            def wait_closed(*clients, timeout=10.0):
                deadline = time.monotonic() + timeout
                while True:
                    statuses = [client.project_status()["storage"] for client in clients]
                    if all(status == "closed" for status in statuses):
                        return
                    self.assertLess(
                        time.monotonic(),
                        deadline,
                        f"projects did not close after idle_timeout_ms: {statuses}",
                    )
                    time.sleep(0.025)

            def assert_refused_scoped(port, expect_closed):
                ord_admin = make_client(port, "ordinary")
                ord_scoped = make_client(port, "ordinary", "scoped")
                eco_admin = make_client(port, "economy")
                eco_scoped = make_client(port, "economy", "scoped")

                for fn in (
                    lambda: ord_scoped.kv_get("denied/key"),
                    lambda: ord_scoped.kv_put("denied/key", b"x"),
                    lambda: ord_scoped.document_get("secret_col", "s1"),
                    lambda: ord_scoped.document_insert("secret_col", "s2", {"v": 1}),
                    lambda: ord_scoped.sql_read("SELECT * FROM private_rows"),
                    lambda: ord_scoped.sql("INSERT INTO private_rows VALUES (9, 'bad')"),
                    lambda: ord_scoped.project_status(),
                    lambda: eco_scoped.kv_get("denied/key"),
                    lambda: eco_scoped.kv_put("denied/key", b"x"),
                    lambda: eco_scoped.document_get("hidden", "1"),
                    lambda: eco_scoped.document_create("items", {"fields": []}),
                    lambda: eco_scoped.request({"op": "economy_reclaim", "grant_bytes": 0}),
                    lambda: eco_scoped.project_status(),
                    lambda: ord_scoped.project_wake(),
                    lambda: eco_scoped.project_wake(),
                ):
                    with self.assertRaisesRegex(ServerError, "^forbidden$"):
                        fn()

                if expect_closed:
                    self.assertEqual(ord_admin.project_status()["storage"], "closed")
                    self.assertEqual(eco_admin.project_status()["storage"], "closed")
                else:
                    with self.assertRaisesRegex(ServerError, "^forbidden$"):
                        ord_scoped.sql("INSERT INTO tenant_rows VALUES ('t2', 9, 'cross-tenant')")

            def concurrent_wake(port):
                workers = []
                for idx in range(4):
                    workers.append((
                        "ordinary",
                        make_client(port, "ordinary"),
                        (lambda c, i=idx: c.kv_get("plain-keep") if i % 2 == 0 else c.document_get("items", "doc-1")),
                        (b"v2" if idx % 2 == 0 else {"name": "first-updated"}),
                    ))
                for _ in range(2):
                    workers.append((
                        "ordinary-other",
                        make_client(port, "ordinary-other"),
                        lambda c: c.sql_read("SELECT id, label FROM public_rows ORDER BY id")["rows"],
                        [[1, "other-project"]],
                    ))
                for idx in range(4):
                    workers.append((
                        "economy",
                        make_client(port, "economy"),
                        (lambda c, i=idx: c.kv_get("same-both") if i % 2 == 0 else c.document_get("items", "same-both")),
                        (b"kv-alive" if idx % 2 == 0 else {"source": "doc", "v": 2}),
                    ))

                barrier = threading.Barrier(len(workers), timeout=5)

                def run_worker(project, client, fn, expected):
                    barrier.wait()
                    try:
                        actual = fn(client)
                    except ServerError as err:
                        if err.code == "busy":
                            return project, "busy"
                        raise
                    self.assertEqual(actual, expected)
                    return project, "ok"

                with ThreadPoolExecutor(max_workers=len(workers)) as pool:
                    futures = [pool.submit(run_worker, *w) for w in workers]
                    outcomes = [future.result(timeout=10) for future in futures]

                for project in ("ordinary", "ordinary-other", "economy"):
                    project_outcomes = [status for p, status in outcomes if p == project]
                    self.assertGreaterEqual(
                        project_outcomes.count("ok"),
                        1,
                        f"expected at least one concurrent wake success for {project}: {outcomes}",
                    )
                    self.assertEqual(make_client(port, project).project_status()["storage"], "open")

            def verify_state(port):
                ord_admin = make_client(port, "ordinary")
                ord_scoped = make_client(port, "ordinary", "scoped")
                other_admin = make_client(port, "ordinary-other")
                eco_admin = make_client(port, "economy")
                eco_scoped = make_client(port, "economy", "scoped")

                # Ordinary KV, document, and SQL acknowledged state & deleted keys
                self.assertEqual(ord_admin.kv_get("plain-keep"), b"v2")
                self.assertIsNone(ord_admin.kv_get("plain-del"))
                self.assertEqual(ord_scoped.kv_get("allowed/k1"), b"scoped-v1")
                self.assertEqual(ord_admin.document_get("items", "doc-1"), {"name": "first-updated"})
                self.assertEqual(ord_scoped.document_get("items", "doc-scoped"), {"by": "scoped"})
                self.assertEqual(ord_admin.document_get("secret_col", "s1"), {"secret": True})
                self.assertIsNone(ord_admin.document_get("items", "doc-del"))

                # SQL isolation across projects and scoped row filters
                self.assertEqual(
                    ord_admin.sql_read("SELECT id, label FROM public_rows ORDER BY id")["rows"],
                    [[1, "alpha"]],
                )
                self.assertEqual(
                    other_admin.sql_read("SELECT id, label FROM public_rows ORDER BY id")["rows"],
                    [[1, "other-project"]],
                )
                self.assertEqual(
                    ord_admin.sql_read("SELECT tenant, id, note FROM tenant_rows ORDER BY id")["rows"],
                    [["t1", 1, "mine"], ["t2", 2, "theirs"], ["t1", 3, "scoped-mine"]],
                )
                self.assertEqual(
                    ord_scoped.sql_read("SELECT id, note FROM tenant_rows ORDER BY id")["rows"],
                    [[1, "mine"], [3, "scoped-mine"]],
                )
                assert_refused_scoped(port, expect_closed=False)

                # Economy same-ID KV + document state & deleted keys
                self.assertEqual(eco_admin.kv_get("same-both"), b"kv-alive")
                self.assertEqual(eco_admin.document_get("items", "same-both"), {"source": "doc", "v": 2})
                self.assertIsNone(eco_admin.kv_get("same-kv-deleted"))
                self.assertEqual(eco_admin.document_get("items", "same-kv-deleted"), {"keep": "doc"})
                self.assertEqual(eco_admin.kv_get("same-doc-deleted"), b"kv-kept")
                self.assertIsNone(eco_admin.document_get("items", "same-doc-deleted"))
                self.assertEqual(eco_scoped.kv_get("allowed/eco"), b"scoped-eco")
                self.assertEqual(eco_scoped.document_get("items", "scoped-eco-doc"), {"ok": True})
                for idx in range(60):
                    if idx % 3 == 0:
                        self.assertIsNone(eco_admin.kv_get(f"churn-{idx}"))
                    else:
                        self.assertEqual(eco_admin.kv_get(f"churn-{idx}"), bytes([2]) * 128)
                for idx in range(12):
                    if idx % 2 == 0:
                        self.assertIsNone(eco_admin.document_get("items", f"doc-churn-{idx}"))
                    else:
                        self.assertEqual(eco_admin.document_get("items", f"doc-churn-{idx}"), {"round": 2, "idx": idx})

                # Economy SQL remains refused and SQL log never opened
                with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                    eco_admin.sql("CREATE TABLE forbidden_eco (id INT PRIMARY KEY)")
                with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                    eco_admin.sql_read("SELECT 1")
                self.assertFalse((data_root / "economy" / "sql" / "records.log").exists())

            server1, port1 = start_server()
            ord_admin = make_client(port1, "ordinary")
            ord_scoped = make_client(port1, "ordinary", "scoped")
            other_admin = make_client(port1, "ordinary-other")
            eco_admin = make_client(port1, "economy")
            eco_scoped = make_client(port1, "economy", "scoped")

            for client in (ord_admin, other_admin, eco_admin):
                self.assertEqual(client.project_status()["storage"], "closed")
            for scoped in (ord_scoped, eco_scoped):
                self.assertEqual(scoped.request({"op": "project_ping"}), {"authenticated": True})
                with self.assertRaisesRegex(ServerError, "^invalid_request$"):
                    scoped.request({"op": "project_ping"}, kv_layout="x")
            assert_refused_scoped(port1, expect_closed=True)

            for client in (ord_admin, eco_admin):
                self.assertEqual(client.project_status()["idle_timeout_ms"], 1000)
                self.assertEqual(client.project_wake(), {"storage": "open"})
                self.assertEqual(client.project_status()["storage"], "open")
            self.assertEqual(other_admin.project_status()["storage"], "closed")

            # Populate ordinary project (KV, documents, SQL) and ordinary-other (SQL isolation)
            ord_admin.kv_put("plain-keep", b"v1")
            ord_admin.kv_put("plain-keep", b"v2")
            ord_admin.kv_put("plain-del", b"gone")
            ord_admin.kv_delete("plain-del")
            ord_scoped.kv_put("allowed/k1", b"scoped-v1")

            ord_admin.document_create("items", {"fields": []})
            ord_admin.document_create("secret_col", {"fields": []})
            ord_admin.document_insert("items", "doc-1", {"name": "first"})
            ord_admin.document_replace("items", "doc-1", {"name": "first-updated"})
            ord_admin.document_insert("items", "doc-del", {"name": "temp"})
            ord_admin.document_delete("items", "doc-del")
            ord_admin.document_insert("secret_col", "s1", {"secret": True})
            ord_scoped.document_insert("items", "doc-scoped", {"by": "scoped"})

            ord_admin.sql("CREATE TABLE public_rows (id INT PRIMARY KEY, label VARCHAR(64))")
            ord_admin.sql("CREATE TABLE private_rows (id INT PRIMARY KEY, secret VARCHAR(64))")
            ord_admin.sql(
                "CREATE TABLE tenant_rows (tenant VARCHAR(16), id INT, note VARCHAR(64), PRIMARY KEY (tenant, id))"
            )
            ord_admin.sql("INSERT INTO public_rows VALUES (1, 'alpha'), (2, 'beta')")
            ord_admin.sql("DELETE FROM public_rows WHERE id = 2")
            ord_admin.sql("INSERT INTO private_rows VALUES (1, 'top-secret')")
            ord_admin.sql("INSERT INTO tenant_rows VALUES ('t1', 1, 'mine'), ('t2', 2, 'theirs')")
            ord_scoped.sql("INSERT INTO tenant_rows VALUES ('t1', 3, 'scoped-mine')")

            other_admin.sql("CREATE TABLE public_rows (id INT PRIMARY KEY, label VARCHAR(64))")
            other_admin.sql("INSERT INTO public_rows VALUES (1, 'other-project')")

            # Populate economy project with economy_documents=True and same IDs in KV & documents
            eco_admin.document_create("items", {"fields": []})
            eco_admin.document_create("hidden", {"fields": []})

            eco_admin.kv_put("same-both", b"kv-alive")
            eco_admin.document_insert("items", "same-both", {"source": "doc", "v": 1})
            eco_admin.document_replace("items", "same-both", {"source": "doc", "v": 2})

            eco_admin.kv_put("same-kv-deleted", b"kv-temp")
            eco_admin.document_insert("items", "same-kv-deleted", {"keep": "doc"})
            eco_admin.kv_delete("same-kv-deleted")

            eco_admin.kv_put("same-doc-deleted", b"kv-kept")
            eco_admin.document_insert("items", "same-doc-deleted", {"keep": "gone"})
            eco_admin.document_delete("items", "same-doc-deleted")

            eco_scoped.kv_put("allowed/eco", b"scoped-eco")
            self.assertEqual(eco_scoped.kv_keys("allowed/"), {"keys": ["allowed/eco"], "next_after": None})
            with self.assertRaises(ServerError) as denied:
                eco_scoped.kv_keys()
            self.assertEqual(denied.exception.code, "forbidden")
            with eco_admin.open_session() as session:
                first = session.kv_keys("same-", limit=1)
                self.assertEqual(first, {"keys": ["same-both"], "next_after": "same-both"})
                self.assertEqual(session.kv_keys("same-", after=first["next_after"], limit=1),
                                 {"keys": ["same-doc-deleted"], "next_after": None})
            eco_scoped.document_insert("items", "scoped-eco-doc", {"ok": True})

            for round_idx in range(3):
                payload = bytes([round_idx]) * 128
                for idx in range(60):
                    eco_admin.kv_put(f"churn-{idx}", payload)
                for idx in range(12):
                    if round_idx == 0:
                        eco_admin.document_insert("items", f"doc-churn-{idx}", {"round": round_idx, "idx": idx})
                    else:
                        eco_admin.document_replace("items", f"doc-churn-{idx}", {"round": round_idx, "idx": idx})
            for idx in range(0, 60, 3):
                eco_admin.kv_delete(f"churn-{idx}")
            for idx in range(0, 12, 2):
                eco_admin.document_delete("items", f"doc-churn-{idx}")

            # Grant 0 economy reclaim and limit/permission checks
            with self.assertRaisesRegex(ServerError, "^limit$"):
                eco_admin.request({"op": "economy_reclaim", "grant_bytes": 1})
            with self.assertRaisesRegex(ServerError, "^invalid_operation$"):
                ord_admin.request({"op": "economy_reclaim", "grant_bytes": 0})
            reclaim_report = eco_admin.request({"op": "economy_reclaim", "grant_bytes": 0})
            self.assertLess(reclaim_report["new_bytes"], reclaim_report["old_bytes"])
            self.assertEqual(
                eco_admin.project_usage()["economy_data"]["used_bytes"],
                reclaim_report["new_bytes"],
            )
            verify_state(port1)

            # Observe idle_timeout_ms storage close, refuse scoped requests while closed, then concurrent wake
            wait_closed(ord_admin, other_admin, eco_admin)
            # A status string alone cannot prove that the idle worker has
            # released its handles. Acquire all previously used stores together.
            with ExitStack() as locks:
                for directory in ("ordinary/data", "ordinary/sql", "ordinary-other/sql", "economy/data"):
                    lock = locks.enter_context((data_root / directory / "store.lock").open("rb"))
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert_refused_scoped(port1, expect_closed=True)
            concurrent_wake(port1)
            verify_state(port1)

            # Process restart: clean stop, start again, observe closed, concurrent wake, verify state & writes
            stop_process(server1)
            self.assertEqual(server1.returncode, 0, "server did not drain cleanly")
            server2, port2 = start_server()
            for project in ("ordinary", "ordinary-other", "economy"):
                self.assertEqual(make_client(port2, project).project_status()["storage"], "closed")
            assert_refused_scoped(port2, expect_closed=True)
            concurrent_wake(port2)
            verify_state(port2)

            ord_restarted = make_client(port2, "ordinary")
            eco_restarted = make_client(port2, "economy")
            ord_restarted.sql("INSERT INTO public_rows VALUES (99, 'after-restart')")
            self.assertEqual(
                ord_restarted.sql_read("SELECT id, label FROM public_rows ORDER BY id")["rows"],
                [[1, "alpha"], [99, "after-restart"]],
            )
            self.assertEqual(
                make_client(port2, "ordinary-other").sql_read("SELECT id, label FROM public_rows")["rows"],
                [[1, "other-project"]],
            )
            eco_restarted.kv_put("post-restart", b"fresh")
            eco_restarted.document_insert("items", "post-restart", {"after": True})
            self.assertEqual(eco_restarted.kv_get("post-restart"), b"fresh")
            self.assertEqual(eco_restarted.document_get("items", "post-restart"), {"after": True})
            stop_process(server2)
            self.assertEqual(server2.returncode, 0, "restarted server did not drain cleanly")


if __name__ == "__main__":
    unittest.main()

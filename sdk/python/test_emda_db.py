"""Integration test against the Rust service with its default hybrid TLS policy."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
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
                with self.assertRaisesRegex(ConnectError, "did not negotiate"):
                    Client(**remote).open_session()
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
                client.kv_put("routed", b"\xca\xfe")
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


if __name__ == "__main__":
    unittest.main()

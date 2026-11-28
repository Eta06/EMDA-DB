"""Integration test against the Rust service with its default hybrid TLS policy."""

import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
import unittest

from emda_db import Client, ConnectError, ServerError


class ClientTest(unittest.TestCase):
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
            config.write_text(json.dumps({
                "bind": "127.0.0.1:0", "data_root": str(data_root),
                "tls_cert": str(cert), "tls_key": str(key),
                "max_connections": 8, "timeout_ms": 3000, "projects": [{
                    "id": "app", "max_in_flight": 4, "max_live_keys_per_store": 128,
                    "data_log_bytes": 65536, "sql_log_bytes": 65536, "credentials": [{
                        "id": "operator", "role": "admin", "expires_unix_seconds": 4102444800,
                        "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest(),
                    }],
                }],
            }))
            default_binary = Path(__file__).resolve().parents[2] / "target/debug/emda-server"
            binary = os.environ.get("EMDA_SERVER", default_binary)
            with subprocess.Popen([binary, config], stdout=subprocess.PIPE, text=True) as server:
                try:
                    with selectors.DefaultSelector() as selector:
                        selector.register(server.stdout, selectors.EVENT_READ)
                        self.assertTrue(selector.select(5), "server readiness timed out")
                        ready = server.stdout.readline().strip()
                    self.assertRegex(ready, r"^READY 127\.0\.0\.1:[0-9]+$")
                    options = {
                        "host": "127.0.0.1", "port": int(ready.rsplit(":", 1)[1]),
                        "server_name": "localhost", "project": "app",
                        "credential": "operator", "ca_file": cert, "token": token,
                    }
                    client = Client(**options)
                    self.assertEqual(client.project_status()["storage"], "open")
                    self.assertIsNone(client.kv_get("key"))
                    client.kv_put("key", b"\x00\xff")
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
                    with self.assertRaises(ValueError):
                        client.sql("SELECT ?", [1 << 63])
                    with self.assertRaisesRegex(ServerError, "^unauthorized$"):
                        Client(**(options | {"token": "02" * 32})).project_status()
                    with self.assertRaises(ConnectError):
                        Client(**(options | {"server_name": "wrong.example"})).project_status()
                finally:
                    server.terminate()
                    try:
                        server.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()


if __name__ == "__main__":
    unittest.main()

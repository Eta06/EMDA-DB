"""Smoke-test the actual Lens subprocess against an isolated TLS server."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
# test_app.sh points this at the copy inside a relocated Lens.app.
BRIDGE = os.getenv("EMDA_LENS_BRIDGE", Path(__file__).with_name("bridge.py"))
sys.path.insert(0, str(ROOT / "sdk" / "python"))
from emda_db import Client
from test_emda_db import ready_port


class LensBridgeTest(unittest.TestCase):
    def test_normal(self):
        self.check_connection({})

    def test_economy(self):
        self.check_connection({"economy_data_bytes": 64 << 20})

    def check_connection(self, profile):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            data.mkdir(mode=0o700)
            cert, key, config = root / "cert.pem", root / "key.pem", root / "server.json"
            tls = root / "tls.cnf"
            tls.write_text(
                "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=ext\n"
                "[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost\n"
                "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                "extendedKeyUsage=serverAuth\n"
            )
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-days", "1", "-config", tls, "-keyout", key, "-out", cert],
                           capture_output=True, check=True)
            tokens = {role: secrets.token_hex(32) for role in ("read", "admin", "scoped")}
            config.write_text(json.dumps({
                "bind": "127.0.0.1:0", "data_root": str(data), "tls_cert": str(cert),
                "tls_key": str(key), "max_connections": 8, "timeout_ms": 3000,
                "projects": [{**profile, "id": "app", "max_live_keys_per_store": 128, "max_in_flight": 4,
                              "data_log_bytes": 65536, "sql_log_bytes": 65536,
                              "credentials": [{"id": role, "role": "read" if role == "scoped" else role,
                                  **({"scope": {"kv_prefixes": {"a/": "read"}}} if role == "scoped" else {}),
                                  "expires_unix_seconds": 4102444800,
                                  "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}
                                  for role, token in tokens.items()]}],
            }))
            binary = os.getenv("EMDA_SERVER", ROOT / "target/debug/emda-server")
            with subprocess.Popen([binary, config], stdout=subprocess.PIPE, text=True) as server:
                try:
                    endpoint = dict(host="127.0.0.1", port=ready_port(server), project="app",
                                    ca_file=str(cert), server_name="localhost")
                    writer = Client(**endpoint, credential="admin", token=tokens["admin"])
                    writer.kv_put("şehir", "İzmir".encode())
                    writer.kv_put("binary", b"\xff")

                    def call(op, **fields):
                        req = {**endpoint, "credential": "read", "api_key": tokens["read"],
                               "op": op, **fields}
                        result = subprocess.run(
                            [sys.executable, "-I", BRIDGE],
                            input=json.dumps(req), text=True, capture_output=True,
                            check=True, timeout=10,
                        )
                        self.assertNotIn(req["api_key"], result.stdout + result.stderr)
                        return json.loads(result.stdout)

                    self.assertEqual(call("check"), {"ok": True})
                    self.assertTrue(call("connect")["ok"])
                    scoped = {"credential": "scoped", "api_key": tokens["scoped"]}
                    self.assertTrue(call("connect", prefix="a/", **scoped)["ok"])
                    self.assertFalse(call("keys", prefix="", **scoped)["ok"])
                    keys = [f"a/{i:02d}" for i in range(40)] + ["a/e\u0301", "a/é"]
                    for name in keys:
                        writer.kv_put(name, b"v")
                    first = call("keys", prefix="a/", **scoped)
                    self.assertEqual(first, {"ok": True, "keys": keys[:40], "next": keys[39]})
                    second = call("keys", prefix="a/", after=first["next"], **scoped)
                    self.assertEqual(second, {"ok": True, "keys": keys[40:], "next": None})
                    self.assertFalse(call("connect", api_key="00" * 32)["ok"])
                    self.assertFalse(call("connect", server_name="other.invalid")["ok"])
                    self.assertFalse(call("get", key="binary")["ok"])
                    self.assertEqual(call("get", key="missing"), {"ok": True, "value": None})

                    # Writes with a credential that may write.
                    admin = {"credential": "admin", "api_key": tokens["admin"]}
                    # Create a brand-new key.
                    self.assertEqual(call("put", key="w/new", value="hello", **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/new", **admin), {"ok": True, "value": "hello"})
                    # Update it: an overwrite, with no version check.
                    self.assertEqual(call("put", key="w/new", value="changed", **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/new", **admin), {"ok": True, "value": "changed"})
                    # Unicode round-trips byte-for-byte, including a combining mark and a non-BMP character.
                    unicode_value = "İzmir café crépe 😀 \U0001F30D"
                    self.assertEqual(call("put", key="w/ünïcode", value=unicode_value, **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/ünïcode", **admin), {"ok": True, "value": unicode_value})
                    # An empty value is stored, not treated as absent.
                    self.assertEqual(call("put", key="w/empty", value="", **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/empty", **admin), {"ok": True, "value": ""})
                    # Delete removes the key.
                    self.assertEqual(call("delete", key="w/new", **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/new", **admin), {"ok": True, "value": None})
                    # A value larger than Lens stores is refused locally, before any network call.
                    oversize = call("put", key="w/big", value="x" * (128 * 1024 + 1), **admin)
                    self.assertFalse(oversize["ok"])
                    self.assertNotIn("indeterminate", oversize)

                    # A read-only credential cannot write or delete; the value is left intact.
                    self.assertFalse(call("put", key="şehir", value="nope")["ok"])
                    self.assertFalse(call("delete", key="şehir")["ok"])
                    # A scoped credential is refused the same way, even within its readable prefix.
                    self.assertFalse(call("put", key="a/00", value="nope", **scoped)["ok"])
                    self.assertFalse(call("delete", key="a/00", **scoped)["ok"])
                    self.assertEqual(call("get", key="şehir"), {"ok": True, "value": "İzmir"})
                    self.assertEqual(call("get", key="a/00", **scoped), {"ok": True, "value": "v"})
                finally:
                    server.terminate()


if __name__ == "__main__":
    unittest.main()

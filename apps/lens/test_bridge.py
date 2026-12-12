"""Smoke-test the actual Lens subprocess against an isolated TLS server.

Covers the full workspace the bridge serves: KV, documents and SQL, on an
ordinary project and on an economy project (``economy_sql`` + ``economy_documents``),
including scoped refusals, the read-only SQL default, exact int64 values, Unicode
round-trips and survival across a server restart.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import hashlib
import json
import os
from pathlib import Path
import runpy
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
# test_app.sh points this at the copy inside a relocated Lens.app.
BRIDGE = os.getenv("EMDA_LENS_BRIDGE", Path(__file__).with_name("bridge.py"))
sys.path.insert(0, str(ROOT / "sdk" / "python"))
from emda_db import Client, ServerError
from test_emda_db import ready_port

INT64_MAX = (1 << 63) - 1
INT64_MIN = -(1 << 63)


def _make_cert(root):
    cert, key, tls = root / "cert.pem", root / "key.pem", root / "tls.cnf"
    tls.write_text(
        "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=ext\n"
        "[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost\n"
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=serverAuth\n")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-days", "1", "-config", tls, "-keyout", key, "-out", cert],
                   capture_output=True, check=True)
    return cert, key


def _credential(role, token, scope=None):
    entry = {"id": role, "role": role, "expires_unix_seconds": 4102444800,
             "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest()}
    if scope is not None:
        entry["id"] = "scoped"
        entry["scope"] = scope
    return entry


class LensBridgeTest(unittest.TestCase):
    def test_malformed_document_acknowledgement_is_never_retried(self):
        handle = runpy.run_path(str(BRIDGE))["handle"]
        for op in ("document_create", "document_insert", "document_replace"):
            client = Mock(spec=Client)
            with self.subTest(op=op), patch.dict(handle.__globals__, Client=Mock(return_value=client)):
                method = getattr(client, op)
                method.return_value = {"unexpected": True}
                reply = handle(json.dumps(dict(
                    op=op, host="localhost", port=1, server_name="localhost", ca_file="unused",
                    project="test", credential="admin", api_key="unused",
                    collection="items", id="42", document='{"name":"example"}')))
                self.assertFalse(reply["ok"])
                self.assertTrue(reply["indeterminate"])
                method.assert_called_once()

    def test_normal_kv(self):
        self.check_connection({})

    def test_economy_kv(self):
        self.check_connection({"economy_data_bytes": 64 << 20})

    def test_normal_documents_and_sql(self):
        self.check_documents_and_sql({})

    def test_economy_documents_and_sql(self):
        self.check_documents_and_sql(
            {"economy_data_bytes": 64 << 20, "economy_documents": True, "economy_sql": True})

    # MARK: shared plumbing

    def _server_config(self, root, profile, credentials):
        data = root / "data"
        data.mkdir(mode=0o700, exist_ok=True)
        cert, key = _make_cert(root)
        config = root / "server.json"
        config.write_text(json.dumps({
            "bind": "127.0.0.1:0", "data_root": str(data), "tls_cert": str(cert),
            "tls_key": str(key), "max_connections": 8, "timeout_ms": 3000,
            "projects": [{**profile, "id": "app", "max_live_keys_per_store": 128, "max_in_flight": 4,
                          "data_log_bytes": 65536, "sql_log_bytes": 65536, "credentials": credentials}],
        }))
        return cert, config

    def _caller(self, endpoint, default_credential, default_token):
        def call(op, *, credential=default_credential, api_key=default_token, **fields):
            req = {**endpoint, "credential": credential, "api_key": api_key, "op": op, **fields}
            result = subprocess.run(
                [sys.executable, "-I", BRIDGE], input=json.dumps(req), text=True,
                capture_output=True, check=True, timeout=10)
            self.assertNotIn(api_key, result.stdout + result.stderr)
            return json.loads(result.stdout)
        return call

    # MARK: KV (unchanged behaviour through the rewritten bridge)

    def check_connection(self, profile):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tokens = {role: secrets.token_hex(32) for role in ("read", "admin", "scoped")}
            credentials = [
                _credential("read", tokens["read"]),
                _credential("admin", tokens["admin"]),
                _credential("read", tokens["scoped"], scope={"kv_prefixes": {"a/": "read"}}),
            ]
            cert, config = self._server_config(root, profile, credentials)
            binary = os.getenv("EMDA_SERVER", ROOT / "target/debug/emda-server")
            with subprocess.Popen([binary, config], stdout=subprocess.PIPE, text=True) as server:
                try:
                    endpoint = dict(host="127.0.0.1", port=ready_port(server), project="app",
                                    ca_file=str(cert), server_name="localhost")
                    writer = Client(**endpoint, credential="admin", token=tokens["admin"])
                    # All four contenders use the same original bytes. Only one can win.
                    ready = Barrier(4, timeout=5)
                    writer.kv_put("race", b"before")

                    def replace(value):
                        with writer.open_session() as session:
                            ready.wait()
                            try:
                                session.kv_compare_put("race", b"before", value)
                                return value
                            except ServerError as error:
                                self.assertEqual(error.code, "conflict")
                                return None

                    with ThreadPoolExecutor(max_workers=4) as pool:
                        results = list(pool.map(replace, [b"a", b"b", b"c", b"d"]))
                    self.assertEqual([v for v in results if v], [writer.kv_get("race")])
                    with self.assertRaises(ServerError) as rejected:
                        writer.request({"op": "kv_compare_delete", "key": "race", "expected_sha256": "missing"})
                    self.assertEqual(rejected.exception.code, "invalid_request")
                    writer.kv_delete("race")
                    writer.kv_put("şehir", "İzmir".encode())
                    writer.kv_put("binary", b"\xff")
                    call = self._caller(endpoint, "read", tokens["read"])
                    scoped = {"credential": "scoped", "api_key": tokens["scoped"]}
                    admin = {"credential": "admin", "api_key": tokens["admin"]}

                    self.assertEqual(call("check"), {"ok": True})
                    # connect confirms the credential with project_ping; scope is irrelevant to it.
                    self.assertTrue(call("connect")["ok"])
                    self.assertTrue(call("connect", prefix="a/", **scoped)["ok"])
                    self.assertFalse(call("keys", prefix="", **scoped)["ok"])
                    keys = [f"a/{i:02d}" for i in range(40)] + ["a/é", "a/é"]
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

                    self.assertEqual(call("put", key="w/new", value="hello", **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/new", **admin), {"ok": True, "value": "hello"})
                    self.assertEqual(call("put", key="w/new", expected="hello", value="changed", **admin), {"ok": True})
                    for stale in (
                        call("put", key="w/new", value="create again", **admin),
                        call("put", key="w/new", expected="hello", value="stale", **admin),
                        call("delete", key="w/new", expected="hello", **admin),
                        call("put", key="binary", value="text", **admin),
                    ):
                        self.assertFalse(stale["ok"])
                        self.assertIn("re-read", stale["error"])
                    self.assertEqual(writer.kv_get("w/new"), b"changed")
                    self.assertEqual(writer.kv_get("binary"), b"\xff")
                    unicode_value = "İzmir café crépe 😀 \U0001F30D"
                    self.assertEqual(call("put", key="w/ünïcode", value=unicode_value, **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/ünïcode", **admin), {"ok": True, "value": unicode_value})
                    self.assertEqual(call("put", key="w/empty", value="", **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/empty", **admin), {"ok": True, "value": ""})
                    self.assertEqual(call("delete", key="w/new", expected="changed", **admin), {"ok": True})
                    self.assertEqual(call("get", key="w/new", **admin), {"ok": True, "value": None})
                    oversize = call("put", key="w/big", value="x" * (128 * 1024 + 1), **admin)
                    self.assertFalse(oversize["ok"])
                    self.assertNotIn("indeterminate", oversize)

                    self.assertFalse(call("put", key="şehir", value="nope")["ok"])
                    self.assertFalse(call("delete", key="şehir", expected="İzmir")["ok"])
                    self.assertFalse(call("put", key="a/00", value="nope", **scoped)["ok"])
                    self.assertFalse(call("delete", key="a/00", expected="v", **scoped)["ok"])
                    self.assertEqual(call("get", key="şehir"), {"ok": True, "value": "İzmir"})
                    self.assertEqual(call("get", key="a/00", **scoped), {"ok": True, "value": "v"})
                finally:
                    server.terminate()

    # MARK: documents + SQL

    def check_documents_and_sql(self, profile):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tokens = {role: secrets.token_hex(32) for role in ("admin", "scoped")}
            scope = {
                "document_collections": {"items": "write"},
                "sql_tables": {"readable": "read"},
            }
            credentials = [
                _credential("admin", tokens["admin"]),
                _credential("read", tokens["scoped"], scope=scope),
            ]
            cert, config = self._server_config(root, profile, credentials)
            binary = os.getenv("EMDA_SERVER", ROOT / "target/debug/emda-server")
            endpoint = None

            def start():
                nonlocal endpoint
                server = subprocess.Popen([binary, config], stdout=subprocess.PIPE, text=True)
                try:
                    endpoint = dict(host="127.0.0.1", port=ready_port(server), project="app",
                                    ca_file=str(cert), server_name="localhost")
                    return server
                except BaseException:
                    stop(server)
                    raise

            def stop(server):
                with server:
                    server.terminate()
                    try:
                        server.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        raise

            server = start()
            try:
                call = lambda *a, **k: self._caller(endpoint, "admin", tokens["admin"])(*a, **k)
                scoped = {"credential": "scoped", "api_key": tokens["scoped"]}

                # Connecting works for every valid credential, scope aside.
                self.assertTrue(call("connect")["ok"])
                self.assertTrue(call("connect", **scoped)["ok"])

                # --- Documents ---
                self.assertEqual(call("document_create", collection="items"), {"ok": True})
                self.assertEqual(call("document_get", collection="items", id="missing"),
                                 {"ok": True, "found": False})
                # A strict insert: duplicate keys are refused before anything is sent.
                dup = call("document_insert", collection="items", id="1",
                           document='{"a": 1, "a": 2}')
                self.assertFalse(dup["ok"])
                self.assertIn("duplicate", dup["error"].lower())
                self.assertNotIn("indeterminate", dup)
                # Unicode and an exact int64 round-trip with no rounding.
                body = json.dumps({"name": "İzmir", "crépe": "😀", "big": INT64_MAX})
                self.assertEqual(call("document_insert", collection="items", id="42", document=body),
                                 {"ok": True})
                got = call("document_get", collection="items", id="42")
                self.assertTrue(got["ok"] and got["found"])
                self.assertIn(str(INT64_MAX), got["document"])  # exact digits present in the text
                parsed = json.loads(got["document"])
                self.assertEqual(parsed, {"name": "İzmir", "crépe": "😀", "big": INT64_MAX})
                self.assertEqual(parsed["big"], INT64_MAX)
                # Inserting the same ID again is a definite refusal, not a retryable unknown.
                again = call("document_insert", collection="items", id="42", document='{"x": 1}')
                self.assertFalse(again["ok"])
                self.assertNotIn("indeterminate", again)
                # Replace overwrites; replace of a missing ID is a definite not-found.
                self.assertEqual(call("document_replace", collection="items", id="42", document='{"name": "Pınar"}'),
                                 {"ok": True})
                self.assertEqual(json.loads(call("document_get", collection="items", id="42")["document"]),
                                 {"name": "Pınar"})
                self.assertFalse(call("document_replace", collection="items", id="99", document='{"a": 1}')["ok"])
                # Delete reports whether it removed anything.
                self.assertEqual(call("document_delete", collection="items", id="42"),
                                 {"ok": True, "deleted": True})
                self.assertEqual(call("document_delete", collection="items", id="42"),
                                 {"ok": True, "deleted": False})
                # Not an object, and not valid JSON, are both refused locally.
                self.assertFalse(call("document_insert", collection="items", id="7", document='[1,2,3]')["ok"])
                self.assertFalse(call("document_insert", collection="items", id="7", document='{nope}')["ok"])

                # --- SQL ---
                self.assertTrue(call("sql", statement="CREATE TABLE readable (id INTEGER PRIMARY KEY, "
                                     "big INTEGER, r REAL, flag BOOLEAN, note TEXT)")["ok"])
                ins = call("sql", statement="INSERT INTO readable VALUES (?, ?, ?, ?, ?)",
                           params=json.dumps([1, INT64_MAX, 2.5, True, "héllo 🌍"]))
                self.assertEqual(ins["ok"], True)
                self.assertEqual(ins["changed"], 1)
                self.assertEqual(call("sql", statement="INSERT INTO readable VALUES (?, ?, ?, ?, ?)",
                                      params=json.dumps([2, INT64_MIN, -0.5, False, None]))["changed"], 1)
                read = call("sql_read", statement="SELECT id, big, r, flag, note FROM readable ORDER BY id")
                self.assertEqual(read["ok"], True)
                self.assertEqual(read["columns"], ["id", "big", "r", "flag", "note"])
                self.assertEqual(read["table"][0], [
                    {"k": "int", "v": "1"}, {"k": "int", "v": str(INT64_MAX)},
                    {"k": "real", "r": 2.5}, {"k": "bool", "b": True}, {"k": "text", "v": "héllo 🌍"}])
                self.assertEqual(read["table"][1], [
                    {"k": "int", "v": "2"}, {"k": "int", "v": str(INT64_MIN)},
                    {"k": "real", "r": -0.5}, {"k": "bool", "b": False}, {"k": "null"}])
                # The exact int64 digits survive; nothing is rounded to an f64.
                self.assertEqual(read["table"][0][1]["v"], "9223372036854775807")

                # Read-only by default: sql_read refuses any statement that would change data.
                for write in ("DELETE FROM readable", "INSERT INTO readable (id) VALUES (3)",
                              "UPDATE readable SET big = 0", "DROP TABLE readable"):
                    refused = call("sql_read", statement=write)
                    self.assertFalse(refused["ok"], write)
                    self.assertNotIn("indeterminate", refused)
                # A write statement on the write path with no params succeeds.
                self.assertEqual(call("sql", statement="INSERT INTO readable (id) VALUES (3)")["changed"], 1)

                # --- Scoped refusals (forbidden, definite) ---
                self.assertFalse(call("document_insert", collection="secret", id="s", document='{"v": 1}', **scoped)["ok"])
                self.assertFalse(call("document_create", collection="other", **scoped)["ok"])
                write_refusal = call("sql", statement="INSERT INTO readable (id) VALUES (4)", **scoped)
                self.assertFalse(write_refusal["ok"])
                self.assertNotIn("indeterminate", write_refusal)
                # The scoped read credential may read its one readable table.
                self.assertTrue(call("sql_read", statement="SELECT id FROM readable ORDER BY id", **scoped)["ok"])

                # --- Reboot: documents and rows persist across a restart ---
                call("document_insert", collection="items", id="keep",
                     document=json.dumps({"survives": True, "n": INT64_MAX}))
                stop(server)
                server = start()
                after = call("document_get", collection="items", id="keep")
                self.assertTrue(after["ok"] and after["found"])
                self.assertEqual(json.loads(after["document"]), {"survives": True, "n": INT64_MAX})
                rows = call("sql_read", statement="SELECT id FROM readable ORDER BY id")
                self.assertEqual(rows["table"], [[{"k": "int", "v": "1"}], [{"k": "int", "v": "2"}],
                                                 [{"k": "int", "v": "3"}]])
            finally:
                stop(server)


if __name__ == "__main__":
    unittest.main()

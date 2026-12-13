"""Exercise ordered multi-key reads over hybrid TLS on both storage profiles."""

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import unittest

from emda_db import Client, ServerError
from test_conditional_kv import _PROFILES, _ServerFixture, _TOKENS, _server_binary


class KvGetManyTlsTest(unittest.TestCase):
    def test_order_duplicates_binary_empty_and_missing(self):
        binary = bytes(range(256))
        longest = "é" * 511 + "x"
        keys = [longest, "missing", "a", longest, "missing"]
        expected = [binary, None, b"", binary, None]
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    writer = fx.client(profile, "writer")
                    writer.kv_put(longest, binary)
                    writer.kv_put("a", b"")
                    reader = fx.client(profile, "reader")
                    self.assertEqual(reader.kv_get_many(keys), expected)
                    with reader.open_session() as session:
                        self.assertEqual(session.kv_get_many(keys), expected)
                        self.assertEqual(session.kv_get_many(["a"] * 64), [b""] * 64)
                        writer.kv_delete("a")
                        self.assertEqual(session.kv_get_many(["a"]), [None])

    def test_entire_batch_requires_read_access_before_wake(self):
        fx = _ServerFixture()
        config = json.loads(fx.config_path.read_text())
        for project in config["projects"]:
            project["idle_timeout_ms"] = 60000
        fx.config_path.write_text(json.dumps(config))
        with fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    reader = fx.client(profile, "scoped-reader")
                    writer = fx.client(profile, "scoped-writer")
                    allowed = ["app/key", "app/ro/key"]
                    self.assertEqual(admin.project_status()["storage"], "closed")
                    with reader.open_session() as session:
                        for denied in ("app", "app2/key", "outside/key"):
                            with self.assertRaises(ServerError) as ctx:
                                session.kv_get_many([*allowed, denied])
                            self.assertEqual(ctx.exception.code, "forbidden")
                        with self.assertRaises(ServerError) as ctx:
                            writer.kv_get_many(["ingest/event", *allowed])
                        self.assertEqual(ctx.exception.code, "forbidden")
                        self.assertEqual(admin.project_status()["storage"], "closed")
                        self.assertEqual(session.kv_get_many(allowed), [None, None])
                        self.assertEqual(admin.project_status()["storage"], "open")
                    admin.kv_put("app/ro/key", b"readable")
                    writer.kv_put("ingest/event", b"private")
                    with writer.open_session() as session:
                        with self.assertRaises(ServerError) as ctx:
                            session.kv_get_many([*allowed, "ingest/event"])
                        self.assertEqual(ctx.exception.code, "forbidden")
                        self.assertEqual(session.kv_get_many(allowed), [None, b"readable"])

    def test_oversized_result_counts_duplicates_and_keeps_session_usable(self):
        value = bytes(range(256)) * 127  # Four copies reach the 127 KiB limit.
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    with fx.client(profile, "admin").open_session() as session:
                        session.kv_put("large", value)
                        session.kv_put("one", b"x")
                        with self.assertRaises(ServerError) as ctx:
                            session.kv_get_many(["large"] * 4 + ["one"])
                        self.assertEqual(ctx.exception.code, "limit")
                        self.assertEqual(session.kv_get_many(["large"] * 4), [value] * 4)

    def test_harbor_denies_before_routing_and_relays_exact_batch_limit(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
        try:
            from sdk_upgrade_matrix import start_ingress
        finally:
            sys.path.pop(0)

        fx = _ServerFixture()
        config = json.loads(fx.config_path.read_text())
        for project in config["projects"]:
            if project["id"] == "economy":
                project["economy_documents"] = True
        fx.config_path.write_text(json.dumps(config))
        with fx, ExitStack() as stack:
            # Stay below the Unix socket path bound even on macOS.
            root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
            projects = json.loads(fx.config_path.read_text())["projects"]
            for project in projects:
                # Deliberate policy skew. The worker must independently refuse
                # this prefix even though the ingress permits the request.
                reader = next(c for c in project["credentials"] if c["id"] == "scoped-reader")
                reader["scope"]["kv_prefixes"]["edge-only/"] = "read"
                # The worker allows app/worker-only/, the ingress does not.
                reader["scope"]["kv_prefixes"]["app/worker-only/"] = "write_only"
            connections = []
            port = start_ingress(stack, _server_binary(), root, fx.port, fx.cert, projects,
                                 ingress_identity=(fx.cert, fx.key),
                                 on_connect=lambda: connections.append(1))

            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    def via(credential):
                        return Client(host="127.0.0.1", port=port, server_name="localhost",
                                      project=profile, credential=credential, ca_file=fx.cert,
                                      token=_TOKENS[profile, credential], timeout=5)

                    reader = via("scoped-reader")
                    writer = via("scoped-writer")
                    worker_reader = fx.client(profile, "scoped-reader")
                    self.assertEqual(worker_reader.kv_get_many(["app/worker-only/x"]), [None])
                    start = len(connections)
                    with reader.open_session() as session:
                        for denied in ("app", "app2/a", "outside/x"):
                            with self.assertRaises(ServerError) as ctx:
                                session.kv_get_many(["app/x"] * 63 + [denied])
                            self.assertEqual(ctx.exception.code, "forbidden")
                        with self.assertRaises(ServerError) as ctx:
                            writer.kv_get_many(["ingest/private", "app/x"])
                        self.assertEqual(ctx.exception.code, "forbidden")
                        for operation in (
                            lambda: session.kv_get_many(["app/x", "app/worker-only/x"]),
                            lambda: session.kv_keys("app/"),
                            lambda: session.kv_get("outside/x"),
                            lambda: session.kv_keys(""),
                            lambda: session.kv_put("app/x", b"blocked"),
                            lambda: writer.kv_delete("app/ro/x"),
                            lambda: writer.kv_compare_put("ingest/x", None, b"x"),
                            lambda: writer.kv_compare_delete("ingest/x", b"x"),
                            lambda: session.document_get("private", "id"),
                            lambda: writer.document_create("private", {"fields": []}),
                            lambda: writer.document_insert("private", "id", {}),
                            lambda: writer.document_replace("private", "id", {}),
                            lambda: writer.document_delete("private", "id"),
                        ):
                            with self.assertRaises(ServerError) as ctx:
                                operation()
                            self.assertEqual(ctx.exception.code, "forbidden")
                        self.assertEqual(len(connections), start)

                        with self.assertRaises(ServerError) as ctx:
                            session.kv_get_many(["app/x", "edge-only/private"])
                        self.assertEqual(ctx.exception.code, "forbidden")
                        self.assertEqual(len(connections), start + 1)

                        value = bytes(range(256)) * 127
                        admin = fx.client(profile, "admin")
                        admin.kv_put("app/big", value)
                        admin.kv_put("app/one", b"x")
                        admin.kv_put("app/empty", b"")
                        keys = ["app/big"] * 4 + ["app/missing", "app/empty"] * 30
                        with self.assertRaises(ServerError) as ctx:
                            session.kv_get_many(keys[:-1] + ["app/one"])
                        self.assertEqual(ctx.exception.code, "limit")
                        self.assertEqual(session.kv_get_many(keys),
                                         [value] * 4 + [None, b""] * 30)
                        self.assertEqual(session.kv_get("app/one"), b"x")
                        self.assertEqual(len(connections), start + 4)

                    # Positive controls for a write-only prefix and a document
                    # operation. The rejected attempts must not disable routing.
                    writer.kv_put("ingest/x", b"accepted")
                    self.assertEqual(admin.kv_get("ingest/x"), b"accepted")
                    via("admin").document_create("private", {"fields": []})
                    via("writer").document_insert("private", "id", {"value": profile})
                    self.assertEqual(via("reader").document_get("private", "id"),
                                     {"value": profile})
                    self.assertEqual(len(connections), start + 8)

    def test_raw_request_requires_bounded_array_of_valid_keys(self):
        malformed = (
            {}, {"keys": "a"}, {"keys": ["a", None]}, {"keys": ["a"], "extra": True},
            {"keys": []}, {"keys": ["a"] * 65}, {"keys": ["a", ""]}, {"keys": ["é" * 512]},
        )
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                admin = fx.client(profile, "admin")
                for fields in malformed:
                    with self.subTest(profile=profile, fields=fields):
                        with self.assertRaises(ServerError) as ctx:
                            admin.request({"op": "kv_get_many", **fields})
                        self.assertEqual(ctx.exception.code, "invalid_request")


if __name__ == "__main__":
    unittest.main()

"""Real two-leg TLS checks of ingress and worker policy on both profiles."""

from contextlib import ExitStack
from functools import partial
import json
from pathlib import Path
import sys
import tempfile
import unittest

from emda_db import Client, ServerError
from test_conditional_kv import _PROFILES, _ServerFixture, _TOKENS, _server_binary


def _ingress(stack, fx, projects):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    try:
        from sdk_upgrade_matrix import start_ingress
    finally:
        sys.path.pop(0)

    # Stay below the Unix socket path bound even on macOS.
    root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
    connections = []
    port = start_ingress(stack, _server_binary(), root, fx.port, fx.cert, projects,
                         ingress_identity=(fx.cert, fx.key),
                         on_connect=lambda: connections.append(1))

    def client(profile, credential):
        return Client(host="127.0.0.1", port=port, server_name="localhost",
                      project=profile, credential=credential, ca_file=fx.cert,
                      token=_TOKENS[profile, credential], timeout=5)

    return client, connections


class HarborGrantsTest(unittest.TestCase):
    def test_harbor_sql_and_admin_grants_before_worker_connect(self):
        fx = _ServerFixture()
        config = json.loads(fx.config_path.read_text())
        for project in config["projects"]:
            if project["id"] == "economy":
                project["economy_sql"] = True
            project["idle_timeout_ms"] = 60000
            for cred in project["credentials"]:
                if cred["id"] == "scoped-writer":
                    cred["scope"].update(sql_tables={"items": "write", "local_only": "read"},
                                         sql_row_filters={"items": {"column": "tenant", "equals": "a"}})
        fx.config_path.write_text(json.dumps(config))
        with fx, ExitStack() as stack:
            projects = config["projects"]
            for project in projects:
                for cred in project["credentials"]:
                    if cred["id"] == "scoped-writer":
                        grants = cred["scope"]["sql_tables"]
                        grants["edge_only"] = grants.pop("local_only")
            client, connections = _ingress(stack, fx, projects)
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    via = partial(client, profile)

                    admin = fx.client(profile, "admin")
                    self.assertEqual(admin.project_status()["storage"], "closed")
                    start = len(connections)
                    with via("scoped-writer").open_session() as session:
                        for operation in (
                            session.project_status, session.project_usage, session.project_wake,
                            lambda: session.request({"op": "economy_reclaim", "grant_bytes": 0}),
                            lambda: session.sql_read("SELECT * FROM local_only"),
                            lambda: session.sql("DELETE FROM items WHERE id = 1"),
                            lambda: via("reader").sql("DELETE FROM items WHERE id = 1"),
                            lambda: via("writer").sql("CREATE TABLE x (id INTEGER PRIMARY KEY)"),
                        ):
                            with self.assertRaises(ServerError) as ctx:
                                operation()
                            self.assertEqual(ctx.exception.code, "forbidden")
                        self.assertEqual(len(connections), start)
                        self.assertEqual(admin.project_status()["storage"], "closed")
                        with self.assertRaises(ServerError) as ctx:
                            session.sql_read("SELECT * FROM edge_only")
                        self.assertEqual(ctx.exception.code, "forbidden")
                        self.assertEqual(len(connections), start + 1)
                        self.assertEqual(admin.project_status()["storage"], "closed")
                        self.assertEqual(session.request({"op": "project_ping"}), {"authenticated": True})

                    # Setup on other connections can outlast the server's one-second
                    # session idle limit. Keep the denial and filtered read together.
                    self.assertEqual(via("admin").project_wake()["storage"], "open")
                    via("admin").sql("CREATE TABLE items (id INTEGER PRIMARY KEY, tenant TEXT)")
                    via("writer").sql("INSERT INTO items VALUES (1, 'a'), (2, 'b')")
                    with via("scoped-writer").open_session() as session:
                        with self.assertRaises(ServerError) as ctx:
                            session.sql_read("SELECT * FROM local_only")
                        self.assertEqual(ctx.exception.code, "forbidden")
                        self.assertEqual(session.sql_read("SELECT id FROM items")["rows"], [[1]])
                    self.assertEqual(via("reader").sql("SELECT id FROM items ORDER BY id")["rows"],
                                     [[1], [2]])
                    self.assertEqual(len(connections), start + 7)

    def test_harbor_denies_before_routing_and_relays_exact_batch_limit(self):
        fx = _ServerFixture()
        config = json.loads(fx.config_path.read_text())
        for project in config["projects"]:
            if project["id"] == "economy":
                project["economy_documents"] = True
        fx.config_path.write_text(json.dumps(config))
        with fx, ExitStack() as stack:
            projects = json.loads(fx.config_path.read_text())["projects"]
            for project in projects:
                # Deliberate policy skew. The worker must independently refuse
                # this prefix even though the ingress permits the request.
                reader = next(c for c in project["credentials"] if c["id"] == "scoped-reader")
                reader["scope"]["kv_prefixes"]["edge-only/"] = "read"
                writer = next(c for c in project["credentials"] if c["id"] == "scoped-writer")
                writer["scope"]["kv_prefixes"]["edge-only/"] = "write"
                # The worker allows app/worker-only/, the ingress does not.
                reader["scope"]["kv_prefixes"]["app/worker-only/"] = "write_only"
            client, connections = _ingress(stack, fx, projects)
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    via = partial(client, profile)

                    reader = via("scoped-reader")
                    writer = via("scoped-writer")
                    worker_reader = fx.client(profile, "scoped-reader")
                    self.assertEqual(worker_reader.kv_get_many(["app/worker-only/x"]), [None])
                    # Finish durable writes before opening the reader session.
                    value = bytes(range(256)) * 127
                    admin = fx.client(profile, "admin")
                    admin.kv_put("app/big", value)
                    admin.kv_put("app/one", b"x")
                    admin.kv_put("app/empty", b"")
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
                            lambda: writer.kv_put_many([("app/x", b"x"), ("app/ro/x", b"y")]),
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
                    with self.assertRaises(ServerError) as ctx:
                        writer.kv_put_many([("app/x", b"x"), ("edge-only/x", b"y")])
                    self.assertEqual(ctx.exception.code, "forbidden")
                    self.assertEqual(len(connections), start + 9)
                    self.assertEqual(admin.kv_get_many(["app/x", "edge-only/x"]), [None, None])
                    writer.kv_put_many([("app/x", b""), ("ingest/x", b"updated")])
                    self.assertEqual(len(connections), start + 10)
                    self.assertEqual(admin.kv_get_many(["app/x", "ingest/x"]), [b"", b"updated"])


if __name__ == "__main__":
    unittest.main()

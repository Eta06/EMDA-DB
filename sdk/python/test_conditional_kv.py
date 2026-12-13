"""Real hybrid TLS integration tests for conditional KV on ordinary and economy profiles."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
import threading
import unittest

from emda_db import Client, ServerError

_PROFILES = ("ordinary", "economy")
_EXPIRES = 4102444800
_TOKENS = {
    ("ordinary", "admin"): "11" * 32,
    ("ordinary", "reader"): "12" * 32,
    ("ordinary", "scoped-reader"): "13" * 32,
    ("ordinary", "writer"): "14" * 32,
    ("ordinary", "scoped-writer"): "15" * 32,
    ("economy", "admin"): "21" * 32,
    ("economy", "reader"): "22" * 32,
    ("economy", "scoped-reader"): "23" * 32,
    ("economy", "writer"): "24" * 32,
    ("economy", "scoped-writer"): "25" * 32,
}


def _server_binary():
    if "EMDA_SERVER" in os.environ:
        return os.environ["EMDA_SERVER"]
    return str(Path(__file__).resolve().parents[2] / "target/debug/emda-server")


def _ready_port(server):
    with selectors.DefaultSelector() as selector:
        selector.register(server.stdout, selectors.EVENT_READ)
        if not selector.select(5):
            raise AssertionError("emda-server readiness timed out")
        line = server.stdout.readline().strip()
    if not line.startswith("READY 127.0.0.1:"):
        raise AssertionError(f"unexpected startup response: {line!r}")
    return int(line.rsplit(":", 1)[1])


def _cred(cred_id, role, token, scope=None):
    entry = {
        "id": cred_id,
        "role": role,
        "expires_unix_seconds": _EXPIRES,
        "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest(),
    }
    if scope is not None:
        entry["scope"] = scope
    return entry


def _project_config(project_id, *, economy=False):
    cfg = {
        "id": project_id,
        "max_in_flight": 16,
        "max_live_keys_per_store": 512,
        "data_log_bytes": 65536,
        "sql_log_bytes": 65536,
        "credentials": [
            _cred("admin", "admin", _TOKENS[(project_id, "admin")]),
            _cred("reader", "read", _TOKENS[(project_id, "reader")]),
            _cred(
                "scoped-reader",
                "read",
                _TOKENS[(project_id, "scoped-reader")],
                {"kv_prefixes": {"app/": "read"}},
            ),
            _cred("writer", "write", _TOKENS[(project_id, "writer")]),
            _cred(
                "scoped-writer",
                "write",
                _TOKENS[(project_id, "scoped-writer")],
                {"kv_prefixes": {"app/": "write", "app/ro/": "read", "ingest/": "write_only"}},
            ),
        ],
    }
    if economy:
        cfg["economy_data_bytes"] = 16 * 1024 * 1024
    return cfg


class _ServerFixture:
    def __init__(self):
        self._stack = ExitStack()
        self.root = Path(self._stack.enter_context(tempfile.TemporaryDirectory(prefix="emda-cond-kv-")))
        self.data_root = self.root / "projects"
        self.data_root.mkdir(mode=0o700)
        tls_cnf = self.root / "tls.cnf"
        tls_cnf.write_text(
            "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=extensions\n"
            "[dn]\nCN=localhost\n[extensions]\nsubjectAltName=DNS:localhost\n"
            "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=serverAuth\n"
        )
        self.cert = self.root / "cert.pem"
        self.key = self.root / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-config", tls_cnf, "-keyout", self.key, "-out", self.cert,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        self.config_path = self.root / "server.json"
        self.config_path.write_text(json.dumps({
            "bind": "127.0.0.1:0",
            "data_root": str(self.data_root),
            "tls_cert": str(self.cert),
            "tls_key": str(self.key),
            "max_connections": 32,
            "timeout_ms": 5000,
            "projects": [
                _project_config("ordinary", economy=False),
                _project_config("economy", economy=True),
            ],
        }))
        self.process = None
        self.port = None

    def __enter__(self):
        try:
            self.start()
        except BaseException:
            self._stack.close()
            raise
        return self

    def __exit__(self, *exc):
        self._stack.close()

    def start(self):
        process = subprocess.Popen(
            [_server_binary(), self.config_path],
            stdout=subprocess.PIPE,
            text=True,
        )
        self._stack.callback(self._stop_process, process)
        self.process = process
        self.port = _ready_port(process)
        return self.port

    def restart(self):
        code = self._stop_process(self.process)
        self.process = None
        self.port = None
        self.start()
        return code

    @staticmethod
    def _stop_process(process):
        if process is None:
            return None
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if process.stdout is not None and not process.stdout.closed:
            process.stdout.close()
        return process.returncode

    def client(self, project, credential, timeout=5):
        return Client(
            host="127.0.0.1",
            port=self.port,
            server_name="localhost",
            project=project,
            credential=credential,
            token=_TOKENS[(project, credential)],
            ca_file=self.cert,
            timeout=timeout,
        )


class ConditionalKvIntegrationTest(unittest.TestCase):
    def assert_server_error(self, code, fn):
        with self.assertRaises(ServerError) as ctx:
            fn()
        self.assertEqual(ctx.exception.code, code)

    def test_roles_and_prefix_boundaries_leave_data_unchanged(self):
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    reader = fx.client(profile, "reader")
                    scoped_reader = fx.client(profile, "scoped-reader")
                    writer = fx.client(profile, "writer")
                    scoped_writer = fx.client(profile, "scoped-writer")

                    with admin.open_session() as session:
                        self.assertEqual((session._stream.group() or "").upper(), "X25519MLKEM768")
                        self.assertEqual(session._stream.cipher()[0], "TLS_AES_256_GCM_SHA384")
                        self.assertEqual(session.project_status()["storage"], "open")

                    seeded = {
                        "app/existing": b"\x00seed\xff",
                        "app/ro/locked": b"\x01locked\xfe",
                        "app": b"\x02exact-boundary",
                        "app2/sibling": b"\x03sibling",
                        "outside/secret": b"\x04outside",
                    }
                    for key, value in seeded.items():
                        admin.kv_compare_put(key, None, value)

                    # Read-only roles can read permitted keys but cannot conditional-write or delete.
                    for key, value in seeded.items():
                        self.assertEqual(reader.kv_get(key), value)
                    self.assertEqual(scoped_reader.kv_get("app/existing"), seeded["app/existing"])
                    self.assertEqual(scoped_reader.kv_get("app/ro/locked"), seeded["app/ro/locked"])
                    for out_key in ("app", "app2/sibling", "outside/secret"):
                        self.assert_server_error("forbidden", lambda k=out_key: scoped_reader.kv_get(k))

                    for ro_client in (reader, scoped_reader):
                        for fn in (
                            lambda c=ro_client: c.kv_compare_put("app/ro-new", None, b"bad"),
                            lambda c=ro_client: c.kv_compare_put("app/existing", seeded["app/existing"], b"bad"),
                            lambda c=ro_client: c.kv_compare_delete("app/existing", seeded["app/existing"]),
                            lambda c=ro_client: c.kv_compare_put("outside/ro-new", None, b"bad"),
                            lambda c=ro_client: c.kv_compare_delete("outside/secret", seeded["outside/secret"]),
                        ):
                            self.assert_server_error("forbidden", fn)

                    # Scoped write role is blocked on exact prefix boundary, siblings, outside, and nested read-only child.
                    self.assertEqual(scoped_writer.kv_get("app/ro/locked"), seeded["app/ro/locked"])
                    with scoped_writer.open_session() as session:
                        refused = (
                            lambda: session.kv_compare_put("app", seeded["app"], b"bad"),
                            lambda: session.kv_compare_put("app", None, b"bad"),
                            lambda: session.kv_compare_delete("app", seeded["app"]),
                            lambda: session.kv_compare_put("app2/sibling", seeded["app2/sibling"], b"bad"),
                            lambda: session.kv_compare_put("app2/new", None, b"bad"),
                            lambda: session.kv_compare_delete("app2/sibling", seeded["app2/sibling"]),
                            lambda: session.kv_compare_put("outside/secret", seeded["outside/secret"], b"bad"),
                            lambda: session.kv_compare_put("outside/new", None, b"bad"),
                            lambda: session.kv_compare_delete("outside/secret", seeded["outside/secret"]),
                            lambda: session.kv_compare_put("app/ro/locked", seeded["app/ro/locked"], b"bad"),
                            lambda: session.kv_compare_put("app/ro/new", None, b"bad"),
                            lambda: session.kv_compare_delete("app/ro/locked", seeded["app/ro/locked"]),
                        )
                        for fn in refused:
                            self.assert_server_error("forbidden", fn)

                        # Session stays usable after forbidden refusals and permits allowed prefix writes.
                        session.kv_compare_put("app/çığ", None, b"\x00utf8\xff")
                        self.assertEqual(session.kv_get("app/çığ"), b"\x00utf8\xff")
                        session.kv_compare_put("app/çığ", b"\x00utf8\xff", b"\x10updated")
                        session.kv_compare_delete("app/çığ", b"\x10updated")
                        self.assertIsNone(session.kv_get("app/çığ"))

                    # Every refused target remains untouched and no refused key was created.
                    for key, value in seeded.items():
                        self.assertEqual(admin.kv_get(key), value)
                    for absent in ("app/ro-new", "outside/ro-new", "app2/new", "outside/new", "app/ro/new"):
                        self.assertIsNone(admin.kv_get(absent))

                    # Allowed writes succeed for scoped_writer inside app/ and unscoped writer anywhere.
                    scoped_writer.kv_compare_put("app/existing", seeded["app/existing"], b"\xaa\xbb")
                    self.assertEqual(admin.kv_get("app/existing"), b"\xaa\xbb")
                    writer.kv_compare_put("outside/writer-owned", None, b"ok")
                    writer.kv_compare_put("outside/writer-owned", b"ok", b"ok-2")
                    self.assertEqual(admin.kv_get("outside/writer-owned"), b"ok-2")
                    writer.kv_compare_delete("outside/writer-owned", b"ok-2")
                    self.assertIsNone(admin.kv_get("outside/writer-owned"))

    def test_write_only_grant_does_not_authorize_comparisons(self):
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    writer = fx.client(profile, "scoped-writer")
                    key = "ingest/event"
                    writer.kv_put(key, b"original")
                    self.assert_server_error("forbidden", lambda: writer.kv_get(key))
                    for expected in (b"original", b"different"):
                        self.assert_server_error("forbidden", lambda: writer.kv_compare_put(key, expected, b"new"))
                        self.assert_server_error("forbidden", lambda: writer.kv_compare_delete(key, expected))
                    self.assert_server_error("forbidden", lambda: writer.kv_compare_put("ingest/new", None, b"new"))
                    self.assertIsNone(admin.kv_get("ingest/new"))
                    self.assertEqual(admin.kv_get(key), b"original")
                    writer.kv_delete(key)
                    self.assertIsNone(admin.kv_get(key))

    def test_malformed_put_after_decoded_chunks_preserves_committed_value(self):
        original = bytes(range(256)) * 4 + b"\xff"
        key = "bin/chunk-boundary"
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile), fx.client(profile, "writer").open_session() as writer:
                    writer.kv_put(key, original)
                    for op in ("kv_put", "kv_compare_put"):
                        request = {"op": op, "key": key}
                        if op == "kv_compare_put":
                            request["expected_sha256"] = hashlib.sha256(original).hexdigest()
                        for tail in ("fA", "G0", "å", "0"):
                            request["value_hex"] = "ab" * 1024 + tail
                            self.assert_server_error("invalid_operation", lambda: writer.request(request))
                            self.assertEqual(writer.kv_get(key), original)
                    writer.kv_compare_put(key, original, original[::-1])
            self.assertEqual(fx.restart(), 0)
            for profile in _PROFILES:
                self.assertEqual(fx.client(profile, "admin").kv_get(key), original[::-1])

    def test_binary_empty_missing_and_stale_expectations(self):
        raw_v1 = bytes(range(256))
        raw_v2 = b"\x00\xff\x00\xfe\x80\x7f"
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    writer_a = fx.client(profile, "writer")
                    writer_b = fx.client(profile, "writer")
                    key = "bin/empty-vs-missing"

                    # Missing key must never match empty bytes or arbitrary bytes, nor accept missing delete.
                    self.assert_server_error("conflict", lambda: writer_a.kv_compare_put(key, b"", b"x"))
                    self.assert_server_error("conflict", lambda: writer_a.kv_compare_delete(key, b""))
                    self.assert_server_error("conflict", lambda: writer_a.kv_compare_delete(key, b"x"))
                    with self.assertRaises(TypeError):
                        writer_a.kv_compare_delete(key, None)
                    self.assert_server_error(
                        "invalid_request",
                        lambda: writer_a.request({
                            "op": "kv_compare_delete",
                            "key": key,
                            "expected_sha256": "missing",
                        }),
                    )
                    self.assertIsNone(admin.kv_get(key))

                    # Empty value b"" is distinct from absence None and transitions cleanly with arbitrary binary data.
                    with writer_a.open_session() as session:
                        session.kv_compare_put(key, None, b"")
                        self.assertEqual(session.kv_get(key), b"")
                        self.assert_server_error("conflict", lambda: session.kv_compare_put(key, None, b"dup"))
                        self.assert_server_error("conflict", lambda: session.kv_compare_put(key, b"\x00", b"dup"))
                        self.assert_server_error("conflict", lambda: session.kv_compare_delete(key, b"\x00"))
                        self.assertEqual(admin.kv_get(key), b"")

                        session.kv_compare_put(key, b"", raw_v1)
                        self.assertEqual(session.kv_get(key), raw_v1)
                        self.assert_server_error("conflict", lambda: session.kv_compare_put(key, b"", b"stale"))
                        self.assert_server_error("conflict", lambda: session.kv_compare_delete(key, b""))
                        self.assertEqual(admin.kv_get(key), raw_v1)

                        session.kv_compare_put(key, raw_v1, raw_v2)
                        session.kv_compare_put(key, raw_v2, b"")
                        self.assertEqual(session.kv_get(key), b"")
                        session.kv_compare_delete(key, b"")
                        self.assertIsNone(session.kv_get(key))
                        self.assert_server_error("conflict", lambda: session.kv_compare_delete(key, b""))
                        self.assertIsNone(admin.kv_get(key))

                    # Two-client stale expectations, ABA value match, and post-delete stale refusals.
                    stale_key = "stale/item"
                    writer_a.kv_compare_put(stale_key, None, raw_v1)
                    seen_by_b = writer_b.kv_get(stale_key)
                    self.assertEqual(seen_by_b, raw_v1)

                    writer_a.kv_compare_put(stale_key, raw_v1, raw_v2)
                    self.assert_server_error("conflict", lambda: writer_b.kv_compare_put(stale_key, seen_by_b, b"b"))
                    self.assert_server_error("conflict", lambda: writer_b.kv_compare_delete(stale_key, seen_by_b))
                    self.assertEqual(admin.kv_get(stale_key), raw_v2)

                    # Re-read and restore original bytes (ABA): original digest matches again.
                    current = writer_b.kv_get(stale_key)
                    writer_b.kv_compare_put(stale_key, current, raw_v1)
                    writer_a.kv_compare_put(stale_key, raw_v1, b"\xaa\xbb")
                    self.assertEqual(admin.kv_get(stale_key), b"\xaa\xbb")

                    writer_a.kv_compare_delete(stale_key, b"\xaa\xbb")
                    self.assert_server_error("conflict", lambda: writer_b.kv_compare_put(stale_key, b"\xaa\xbb", b"new"))
                    self.assert_server_error("conflict", lambda: writer_b.kv_compare_delete(stale_key, b"\xaa\xbb"))
                    self.assertIsNone(admin.kv_get(stale_key))

                    # Concurrent create contention: exactly one winner, all others conflict.
                    race_key = "race/create"
                    barrier = threading.Barrier(4, timeout=5)

                    def attempt(idx):
                        payload = bytes([idx, 0x00, 0xFF]) * 8
                        client = fx.client(profile, "writer")
                        barrier.wait()
                        try:
                            client.kv_compare_put(race_key, None, payload)
                            return ("ok", payload)
                        except ServerError as err:
                            self.assertEqual(err.code, "conflict")
                            return ("conflict", None)

                    with ThreadPoolExecutor(max_workers=4) as pool:
                        results = list(pool.map(attempt, range(4)))
                    winners = [payload for status, payload in results if status == "ok"]
                    self.assertEqual(len(winners), 1)
                    self.assertEqual([status for status, _ in results].count("conflict"), 3)
                    self.assertEqual(admin.kv_get(race_key), winners[0])

    def test_overlapping_get_sees_one_committed_value_and_fresh_get_sees_ack(self):
        key = "app/race/🔑"
        # Vary the length and repeat a version-specific digest through the
        # payload so a stale offset or mixed payload cannot pass unnoticed.
        versions = [b"initial" * 600]
        for i in range(4):
            block = hashlib.sha256(bytes([i])).digest()
            versions.extend((block * 127, b"", None, block * 129 + b"\x00\xff"))

        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    admin.kv_put(key, b"discarded")
                    admin.kv_put(key, versions[0])
                    if profile == "economy":
                        admin.request({"op": "economy_reclaim", "grant_bytes": 0})

                    gate = threading.Barrier(3, timeout=10)

                    def lane(writer):
                        role = "scoped-writer" if writer else "scoped-reader"
                        try:
                            with fx.client(profile, role).open_session() as session:
                                self.assertEqual(session.kv_get(key), versions[0])
                                for before, after in zip(versions, versions[1:]):
                                    # The concurrent GET may linearize on either side.
                                    gate.wait()
                                    if writer:
                                        if after is None:
                                            session.kv_compare_delete(key, before)
                                        else:
                                            session.kv_compare_put(key, before, after)
                                    else:
                                        self.assertIn(session.kv_get(key), (before, after))
                                    # The next write cannot start until both readers
                                    # have made a new request after this ACK.
                                    gate.wait()
                                    if not writer:
                                        self.assertEqual(session.kv_get(key), after)
                        except BaseException:
                            gate.abort()
                            raise

                    with ThreadPoolExecutor(max_workers=3) as pool:
                        list(pool.map(lane, (True, False, False)))

            self.assertEqual(fx.restart(), 0)
            for profile in _PROFILES:
                self.assertEqual(fx.client(profile, "reader").kv_get(key), versions[-1])

    def test_reclaim_and_restart_preserve_conditional_kv(self):
        with _ServerFixture() as fx:
            ord_admin = fx.client("ordinary", "admin")
            eco_admin = fx.client("economy", "admin")

            for profile in _PROFILES:
                admin = fx.client(profile, "admin")
                scoped_writer = fx.client(profile, "scoped-writer")
                admin.kv_compare_put("app/ro/keep", None, b"\x99readonly")
                scoped_writer.kv_compare_put("app/bin", None, b"\x00\x01v1")
                scoped_writer.kv_compare_put("app/bin", b"\x00\x01v1", b"\x00\x02v2")
                scoped_writer.kv_compare_put("app/empty", None, b"")
                scoped_writer.kv_compare_put("app/deleted", None, b"\xffgone")
                scoped_writer.kv_compare_delete("app/deleted", b"\xffgone")

            # Generate economy churn using conditional writes/deletes, then reclaim.
            eco_writer = fx.client("economy", "writer")
            for idx in range(40):
                k = f"churn/{idx}"
                eco_writer.kv_compare_put(k, None, bytes([0]) * 128)
                eco_writer.kv_compare_put(k, bytes([0]) * 128, bytes([1]) * 128)
                eco_writer.kv_compare_put(k, bytes([1]) * 128, bytes([2]) * 128)
            for idx in range(0, 40, 2):
                eco_writer.kv_compare_delete(f"churn/{idx}", bytes([2]) * 128)

            self.assert_server_error(
                "forbidden",
                lambda: fx.client("economy", "reader").request({"op": "economy_reclaim", "grant_bytes": 0}),
            )
            self.assert_server_error(
                "forbidden",
                lambda: eco_writer.request({"op": "economy_reclaim", "grant_bytes": 0}),
            )
            self.assert_server_error(
                "invalid_operation",
                lambda: ord_admin.request({"op": "economy_reclaim", "grant_bytes": 0}),
            )

            report = eco_admin.request({"op": "economy_reclaim", "grant_bytes": 0})
            self.assertLess(report["new_bytes"], report["old_bytes"])
            self.assertEqual(eco_admin.project_usage()["economy_data"]["used_bytes"], report["new_bytes"])

            # Verify economy conditional state, stale refusals, and post-reclaim conditional edits.
            eco_scoped = fx.client("economy", "scoped-writer")
            self.assertEqual(eco_admin.kv_get("app/bin"), b"\x00\x02v2")
            self.assertEqual(eco_admin.kv_get("app/empty"), b"")
            self.assertIsNone(eco_admin.kv_get("app/deleted"))
            self.assertEqual(eco_admin.kv_get("app/ro/keep"), b"\x99readonly")
            self.assertEqual(
                eco_admin.kv_keys("app/")["keys"],
                ["app/bin", "app/empty", "app/ro/keep"],
            )
            for idx in range(40):
                expected = None if idx % 2 == 0 else bytes([2]) * 128
                self.assertEqual(eco_admin.kv_get(f"churn/{idx}"), expected)

            self.assert_server_error("conflict", lambda: eco_scoped.kv_compare_put("app/bin", b"\x00\x01v1", b"stale"))
            self.assert_server_error("conflict", lambda: eco_scoped.kv_compare_put("app/empty", None, b"stale"))
            self.assert_server_error("conflict", lambda: eco_scoped.kv_compare_delete("app/deleted", b"\xffgone"))
            self.assertEqual(eco_admin.kv_get("app/bin"), b"\x00\x02v2")
            self.assertEqual(eco_admin.kv_get("app/empty"), b"")
            self.assertIsNone(eco_admin.kv_get("app/deleted"))

            eco_scoped.kv_compare_put("app/bin", b"\x00\x02v2", b"\x00\x03v3")
            eco_scoped.kv_compare_put("app/post-reclaim", None, b"\x10\x20")

            # Clean restart and verify durability, stale conflicts, refusals, and fresh conditional ops on both profiles.
            self.assertEqual(fx.restart(), 0, "server did not drain cleanly before restart")

            expected_bin = {"ordinary": b"\x00\x02v2", "economy": b"\x00\x03v3"}
            stale_bin = {"ordinary": b"\x00\x01v1", "economy": b"\x00\x02v2"}
            for profile in _PROFILES:
                with self.subTest(after_restart=profile):
                    admin = fx.client(profile, "admin")
                    reader = fx.client(profile, "reader")
                    scoped = fx.client(profile, "scoped-writer")

                    self.assertEqual(admin.kv_get("app/bin"), expected_bin[profile])
                    self.assertEqual(admin.kv_get("app/empty"), b"")
                    self.assertIsNone(admin.kv_get("app/deleted"))
                    self.assertEqual(admin.kv_get("app/ro/keep"), b"\x99readonly")
                    if profile == "economy":
                        self.assertEqual(admin.kv_get("app/post-reclaim"), b"\x10\x20")
                        for idx in range(40):
                            want = None if idx % 2 == 0 else bytes([2]) * 128
                            self.assertEqual(admin.kv_get(f"churn/{idx}"), want)

                    # Stale pre-restart expectations and unauthorized mutations fail without altering data.
                    self.assert_server_error("conflict", lambda: scoped.kv_compare_put("app/bin", stale_bin[profile], b"x"))
                    self.assert_server_error("conflict", lambda: scoped.kv_compare_delete("app/bin", stale_bin[profile]))
                    self.assert_server_error("conflict", lambda: scoped.kv_compare_put("app/empty", None, b"x"))
                    self.assert_server_error("conflict", lambda: scoped.kv_compare_put("app/deleted", b"\xffgone", b"x"))
                    self.assert_server_error("forbidden", lambda: reader.kv_compare_put("app/bin", expected_bin[profile], b"x"))
                    self.assert_server_error("forbidden", lambda: scoped.kv_compare_delete("app/ro/keep", b"\x99readonly"))
                    self.assertEqual(admin.kv_get("app/bin"), expected_bin[profile])
                    self.assertEqual(admin.kv_get("app/empty"), b"")
                    self.assertIsNone(admin.kv_get("app/deleted"))
                    self.assertEqual(admin.kv_get("app/ro/keep"), b"\x99readonly")

                    # Fresh post-restart conditional create, replace, and delete succeed.
                    scoped.kv_compare_put("app/bin", expected_bin[profile], b"\x00\x04v4")
                    scoped.kv_compare_put("app/empty", b"", b"\xde\xad")
                    scoped.kv_compare_delete("app/empty", b"\xde\xad")
                    scoped.kv_compare_put("app/deleted", None, b"\x00reborn\xff")

                    self.assertEqual(admin.kv_get("app/bin"), b"\x00\x04v4")
                    self.assertIsNone(admin.kv_get("app/empty"))
                    self.assertEqual(admin.kv_get("app/deleted"), b"\x00reborn\xff")
                    expected_keys = ["app/bin", "app/deleted", "app/ro/keep"]
                    if profile == "economy":
                        expected_keys.insert(2, "app/post-reclaim")
                    self.assertEqual(admin.kv_keys("app/")["keys"], expected_keys)

            self.assertEqual(fx._stop_process(fx.process), 0, "restarted server did not drain cleanly")


if __name__ == "__main__":
    unittest.main()

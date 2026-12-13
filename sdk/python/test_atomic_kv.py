"""Real hybrid TLS integration tests for atomic kv_put_many on ordinary and economy profiles."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading
import unittest

from emda_db import MAX_FRAME_BYTES, ServerError
from test_conditional_kv import _PROFILES, _ServerFixture

_CHURN_COUNT = 40


def _fixture_with_limits(*, data_log_bytes=None, idle_timeout_ms=None):
    fx = _ServerFixture()
    if data_log_bytes is not None or idle_timeout_ms is not None:
        config = json.loads(fx.config_path.read_text())
        for project in config["projects"]:
            if data_log_bytes is not None:
                project["data_log_bytes"] = data_log_bytes
            if idle_timeout_ms is not None:
                project["idle_timeout_ms"] = idle_timeout_ms
        fx.config_path.write_text(json.dumps(config))
    return fx


def _version_payload(tag, index):
    if tag == "empty":
        return b""
    block = hashlib.sha256(f"{tag}:{index}".encode("utf-8")).digest()
    repeats = 3 + (sum(tag.encode("utf-8")) + index) % 4
    return block * repeats + bytes([index, 0x00, 0xFF])


class AtomicKvIntegrationTest(unittest.TestCase):
    def assert_server_error(self, codes, fn):
        allowed = (codes,) if isinstance(codes, str) else tuple(codes)
        with self.assertRaises(ServerError) as ctx:
            fn()
        self.assertIn(ctx.exception.code, allowed)

    def assert_rejected_batch(self, fn):
        with self.assertRaises((ValueError, TypeError, ServerError)) as ctx:
            fn()
        if isinstance(ctx.exception, ServerError):
            self.assertIn(ctx.exception.code, ("invalid_request", "invalid_operation"))

    def test_client_session_and_raw_op_roundtrip_and_boundaries(self):
        # 64 distinct 1023-byte keys exceed the default 64 KiB log on ordinary.
        with _fixture_with_limits(data_log_bytes=512 * 1024) as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    writer = fx.client(profile, "writer")
                    reader = fx.client(profile, "reader")

                    with admin.open_session() as session:
                        self.assertEqual((session._stream.group() or "").upper(), "X25519MLKEM768")
                        self.assertEqual(session._stream.cipher()[0], "TLS_AES_256_GCM_SHA384")
                        self.assertEqual(session.project_status()["storage"], "open")

                    # Minimum 1-entry batch with 1-byte key and full-byte-range payload via Client.
                    binary = bytes(range(256))
                    self.assertIsNone(writer.kv_put_many([("a", binary)]))
                    self.assertEqual(reader.kv_get("a"), binary)

                    # Overwrite existing + insert UTF-8, NUL, JSON-escaped, and empty-value entries.
                    special_entries = [
                        ("a", b""),
                        ("app/çığ/🔑", b"\x00utf8\xff"),
                        ("k\x00v", b"\x01\x02\x03"),
                        ('app/"\\,\n', b"\xde\xad\xbe\xef"),
                    ]
                    self.assertIsNone(writer.kv_put_many(special_entries))
                    self.assertEqual(
                        reader.kv_get_many([key for key, _ in special_entries]),
                        [value for _, value in special_entries],
                    )

                    # Maximum 64 distinct keys, each 1023 UTF-8 bytes with NUL and multi-byte runes.
                    max_prefix = "K\x00K" + "é" * 509
                    max_keys = [max_prefix + f"{i:02d}" for i in range(64)]
                    self.assertTrue(all(len(key.encode("utf-8")) == 1023 for key in max_keys))
                    max_values = [b"" if i % 5 == 0 else bytes([i, 0xFF - i]) for i in range(64)]
                    with writer.open_session() as session:
                        self.assertIsNone(session.kv_put_many(list(zip(max_keys, max_values))))
                        self.assertEqual(session.kv_get_many(max_keys[::-1]), max_values[::-1])

                    # Raw protocol op via both Client.request and Session.request.
                    raw_client_entries = [
                        {"key": "raw/one", "value_hex": "00ff10"},
                        {"key": "raw/empty", "value_hex": ""},
                        {"key": "a", "value_hex": b"updated".hex()},
                    ]
                    self.assertIsNone(writer.request({"op": "kv_put_many", "entries": raw_client_entries}))
                    with writer.open_session() as session:
                        raw_session_entries = [
                            {"key": "raw/two", "value_hex": binary.hex()},
                            {"key": "raw/one", "value_hex": "cafe"},
                        ]
                        self.assertIsNone(session.request({"op": "kv_put_many", "entries": raw_session_entries}))

                    self.assertEqual(
                        reader.kv_get_many(["a", "raw/empty", "raw/one", "raw/two"]),
                        [b"updated", b"", bytes.fromhex("cafe"), binary],
                    )

    def test_roles_prefix_boundaries_write_only_and_mixed_forbidden_leave_no_writes(self):
        with _fixture_with_limits(idle_timeout_ms=60000) as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    reader = fx.client(profile, "reader")
                    scoped_reader = fx.client(profile, "scoped-reader")
                    writer = fx.client(profile, "writer")
                    scoped_writer = fx.client(profile, "scoped-writer")

                    # Forbidden multi-key batch must be rejected before waking closed storage.
                    self.assertEqual(admin.project_status()["storage"], "closed")
                    self.assert_server_error(
                        "forbidden",
                        lambda: scoped_writer.kv_put_many([("app/wake-no", b"1"), ("outside/wake-no", b"2")]),
                    )
                    self.assert_server_error(
                        "forbidden",
                        lambda: reader.kv_put_many([("app/wake-no", b"1")]),
                    )
                    self.assertEqual(admin.project_status()["storage"], "closed")

                    seeded = [
                        ("app/existing", b"\x00seed\xff"),
                        ("app/ro/locked", b"\x01locked\xfe"),
                        ("app", b"\x02exact-boundary"),
                        ("app2/sibling", b"\x03sibling"),
                        ("outside/secret", b"\x04outside"),
                        ("ingest/seeded", b"\x05ingest"),
                    ]
                    self.assertIsNone(admin.kv_put_many(seeded))
                    self.assertEqual(admin.project_status()["storage"], "open")

                    # Read-only roles cannot write via SDK or raw op on single or mixed batches.
                    for ro_client in (reader, scoped_reader):
                        for fn in (
                            lambda c=ro_client: c.kv_put_many([("app/ro-new", b"bad")]),
                            lambda c=ro_client: c.kv_put_many([("app/existing", b"bad"), ("app/ro-new", b"bad")]),
                            lambda c=ro_client: c.request({
                                "op": "kv_put_many",
                                "entries": [{"key": "app/existing", "value_hex": "00"}],
                            }),
                            lambda c=ro_client: c.kv_put_many([("outside/ro-new", b"bad")]),
                        ):
                            self.assert_server_error("forbidden", fn)

                    # Scoped writer supports write_only (ingest/) and write (app/) across a single batch.
                    with scoped_writer.open_session() as session:
                        self.assertIsNone(session.kv_put_many([("ingest/a", b"\x10a"), ("ingest/b", b"")]))
                        self.assert_server_error("forbidden", lambda: session.kv_get("ingest/a"))
                        self.assertIsNone(
                            session.request({
                                "op": "kv_put_many",
                                "entries": [
                                    {"key": "ingest/raw", "value_hex": "abcd"},
                                    {"key": "app/cross", "value_hex": "1234"},
                                ],
                            })
                        )
                        self.assertIsNone(session.kv_put_many([("app/ok", b"ok"), ("ingest/c", b"ok-wo")]))

                        # Mixed batches containing any forbidden key must fail with no partial writes.
                        mixed_forbidden = (
                            [("app/existing", b"mut"), ("app/new-1", b"mut"), ("app/ro/locked", b"mut")],
                            [("app/ro/new", b"mut"), ("app/existing", b"mut")],
                            [("app/existing", b"mut"), ("app", b"mut"), ("app/new-2", b"mut")],
                            [("app2/sibling", b"mut"), ("app/new-3", b"mut")],
                            [("app/existing", b"mut"), ("outside/secret", b"mut")],
                            [("ingest/seeded", b"mut"), ("ingest/new", b"mut"), ("outside/new", b"mut")],
                        )
                        for entries in mixed_forbidden:
                            self.assert_server_error("forbidden", lambda e=entries: session.kv_put_many(e))
                        self.assert_server_error(
                            "forbidden",
                            lambda: session.request({
                                "op": "kv_put_many",
                                "entries": [
                                    {"key": "app/existing", "value_hex": "dead"},
                                    {"key": "outside/raw-no", "value_hex": "beef"},
                                ],
                            }),
                        )

                        # Session stays usable after forbidden refusals.
                        self.assertIsNone(session.kv_put_many([("app/after-refusal", b"\xaa\xbb")]))

                    self.assertEqual(
                        admin.kv_get_many([key for key, _ in seeded]),
                        [value for _, value in seeded],
                    )
                    self.assertEqual(
                        admin.kv_get_many([
                            "ingest/a", "ingest/b", "ingest/raw", "ingest/c",
                            "app/cross", "app/ok", "app/after-refusal",
                        ]),
                        [
                            b"\x10a", b"", bytes.fromhex("abcd"), b"ok-wo",
                            bytes.fromhex("1234"), b"ok", b"\xaa\xbb",
                        ],
                    )
                    self.assertEqual(
                        admin.kv_get_many([
                            "app/wake-no", "outside/wake-no", "app/ro-new", "outside/ro-new",
                            "app/new-1", "app/ro/new", "app/new-2", "app/new-3",
                            "ingest/new", "outside/new", "outside/raw-no",
                        ]),
                        [None] * 11,
                    )

                    # Unscoped writer can atomically write across all prefixes.
                    self.assertIsNone(writer.kv_put_many([
                        ("outside/writer", b"w1"),
                        ("app/ro/writer", b"w2"),
                        ("ingest/writer", b"w3"),
                    ]))
                    self.assertEqual(
                        admin.kv_get_many(["outside/writer", "app/ro/writer", "ingest/writer"]),
                        [b"w1", b"w2", b"w3"],
                    )

    def test_malformed_hex_and_invalid_batches_reject_atomically(self):
        original_a = b"\x01keep-a"
        original_b = b"\x02keep-b"
        with _fixture_with_limits(data_log_bytes=256 * 1024) as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    writer = fx.client(profile, "writer")
                    self.assertIsNone(writer.kv_put_many([("batch/keep-a", original_a), ("batch/keep-b", original_b)]))

                    # Malformed hex in any position or at chunk boundary must return invalid_operation
                    # without writing earlier or later entries, and keep the session open.
                    with writer.open_session() as session:
                        bad_hex_values = ["0", "abc", "AA", "zz", "å"] + ["ab" * 1024 + tail for tail in ("fA", "G0", "å", "0")]
                        for bad_hex in bad_hex_values:
                            self.assert_server_error(
                                "invalid_operation",
                                lambda h=bad_hex: session.request({
                                    "op": "kv_put_many",
                                    "entries": [
                                        {"key": "batch/keep-a", "value_hex": "deadbeef"},
                                        {"key": "batch/mal-mid", "value_hex": h},
                                        {"key": "batch/mal-after", "value_hex": "00"},
                                    ],
                                }),
                            )
                            self.assert_server_error(
                                "invalid_operation",
                                lambda h=bad_hex: session.request({
                                    "op": "kv_put_many",
                                    "entries": [
                                        {"key": "batch/mal-first", "value_hex": h},
                                        {"key": "batch/keep-b", "value_hex": "cafe"},
                                    ],
                                }),
                            )

                        # Session remains usable after invalid_operation.
                        self.assertIsNone(session.kv_put_many([("batch/ok-after-bad-hex", b"clean")]))

                        # Oversized request fails client-side without corrupting the session.
                        with self.assertRaises(ValueError):
                            session.kv_put_many([("batch/too-big", b"x" * (MAX_FRAME_BYTES // 2))])
                        self.assertEqual(session.kv_get("batch/ok-after-bad-hex"), b"clean")

                    # Duplicate, empty, overlong, and out-of-range raw requests are rejected without writes.
                    overlong_ascii = "k" * 1024
                    overlong_utf8 = "é" * 512
                    invalid_raw_ops = [
                        {"op": "kv_put_many"},
                        {"op": "kv_put_many", "entries": []},
                        {"op": "kv_put_many", "entries": "not-a-list"},
                        {"op": "kv_put_many", "entries": [{"key": "batch/keep-a", "value_hex": "00"}], "extra": True},
                        {"op": "kv_put_many", "entries": [{"key": "batch/keep-a"}]},
                        {"op": "kv_put_many", "entries": [{"key": "batch/keep-a", "value_hex": "00", "extra": 1}]},
                        {"op": "kv_put_many", "entries": [{"key": f"over/{i}", "value_hex": "01"} for i in range(65)]},
                        {
                            "op": "kv_put_many",
                            "entries": [
                                {"key": "batch/keep-a", "value_hex": "ff"},
                                {"key": "", "value_hex": "01"},
                                {"key": "batch/empty-absent", "value_hex": "02"},
                            ],
                        },
                        {
                            "op": "kv_put_many",
                            "entries": [
                                {"key": "batch/keep-a", "value_hex": "ff"},
                                {"key": overlong_ascii, "value_hex": "01"},
                                {"key": "batch/long-absent", "value_hex": "02"},
                            ],
                        },
                        {
                            "op": "kv_put_many",
                            "entries": [
                                {"key": "batch/keep-a", "value_hex": "ff"},
                                {"key": overlong_utf8, "value_hex": "01"},
                            ],
                        },
                        {
                            "op": "kv_put_many",
                            "entries": [
                                {"key": "batch/keep-a", "value_hex": "ff"},
                                {"key": "batch/dup", "value_hex": "01"},
                                {"key": "batch/dup-mid", "value_hex": "02"},
                                {"key": "batch/dup", "value_hex": "03"},
                            ],
                        },
                        {
                            "op": "kv_put_many",
                            "entries": [
                                {"key": "batch/dup-same", "value_hex": "01"},
                                {"key": "batch/dup-same", "value_hex": "01"},
                            ],
                        },
                    ]
                    for op in invalid_raw_ops:
                        self.assert_server_error(
                            ("invalid_request", "invalid_operation"),
                            lambda o=op: writer.request(o),
                        )

                    # Python client/session validation or server rejection for invalid batches.
                    invalid_sdk_batches = [
                        [],
                        [(f"over/{i}", b"x") for i in range(65)],
                        [("batch/keep-a", b"mut"), ("", b"bad")],
                        [("batch/keep-a", b"mut"), (overlong_ascii, b"bad")],
                        [("batch/keep-a", b"mut"), (overlong_utf8, b"bad")],
                        [("batch/keep-a", b"mut"), ("batch/dup", b"1"), ("batch/dup", b"2")],
                    ]
                    for batch in invalid_sdk_batches:
                        self.assert_rejected_batch(lambda b=batch: writer.kv_put_many(b))
                        with writer.open_session() as session:
                            self.assert_rejected_batch(lambda b=batch: session.kv_put_many(b))

                    self.assertEqual(
                        admin.kv_get_many([
                            "batch/keep-a", "batch/keep-b", "batch/ok-after-bad-hex",
                            "batch/mal-mid", "batch/mal-after", "batch/mal-first",
                            "batch/empty-absent", "batch/long-absent",
                            "batch/dup", "batch/dup-mid", "batch/dup-same",
                            "over/0", "over/64",
                        ]),
                        [original_a, original_b, b"clean"] + [None] * 10,
                    )

    def test_concurrent_kv_put_many_and_coherent_kv_get_many(self):
        keys = [f"app/coh/{i}" for i in range(8)]
        step_tags = ["init", "alpha", "empty", "beta", "gamma", "empty", "delta"]
        step_batches = {
            tag: [(key, _version_payload(tag, idx)) for idx, key in enumerate(keys)]
            for tag in step_tags
        }
        step_expected = {
            tag: [value for _, value in entries]
            for tag, entries in step_batches.items()
        }

        expected_final = {}
        with _fixture_with_limits(data_log_bytes=256 * 1024) as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile):
                    admin = fx.client(profile, "admin")
                    self.assertIsNone(admin.kv_put_many(step_batches[step_tags[0]]))
                    if profile == "economy":
                        admin.request({"op": "economy_reclaim", "grant_bytes": 0})

                    # Phase 1: overlapping kv_get_many reads see an entire pre- or post-commit batch,
                    # and fresh reads after the write ACK always observe the committed batch.
                    gate = threading.Barrier(3, timeout=10)

                    def barrier_lane(is_writer):
                        role = "scoped-writer" if is_writer else "scoped-reader"
                        try:
                            with fx.client(profile, role).open_session() as session:
                                self.assertEqual(session.kv_get_many(keys), step_expected[step_tags[0]])
                                for before, after in zip(step_tags, step_tags[1:]):
                                    gate.wait()
                                    if is_writer:
                                        self.assertIsNone(session.kv_put_many(step_batches[after]))
                                    else:
                                        seen = session.kv_get_many(keys)
                                        self.assertIn(seen, (step_expected[before], step_expected[after]))
                                    gate.wait()
                                    if not is_writer:
                                        self.assertEqual(session.kv_get_many(keys), step_expected[after])
                        except BaseException:
                            gate.abort()
                            raise

                    with ThreadPoolExecutor(max_workers=3) as pool:
                        list(pool.map(barrier_lane, (True, False, False)))

                    # Phase 2: concurrent writers updating the same key set while readers sample kv_get_many.
                    valid_states = {tuple(step_expected[step_tags[-1]])}
                    writer_tags = {}
                    for wid in (0, 1):
                        for round_idx in range(12):
                            tag = f"w{wid}-r{round_idx}"
                            entries = [(key, _version_payload(tag, idx)) for idx, key in enumerate(keys)]
                            writer_tags[(wid, round_idx)] = entries
                            valid_states.add(tuple(value for _, value in entries))

                    start = threading.Barrier(4, timeout=10)
                    done = threading.Event()

                    def stress_worker(slot):
                        try:
                            start.wait()
                            if slot < 2:
                                with fx.client(profile, "scoped-writer").open_session() as session:
                                    for round_idx in range(12):
                                        self.assertIsNone(session.kv_put_many(writer_tags[(slot, round_idx)]))
                            else:
                                with fx.client(profile, "scoped-reader").open_session() as session:
                                    while not done.is_set():
                                        observed = tuple(session.kv_get_many(keys))
                                        self.assertIn(observed, valid_states)
                        except BaseException:
                            start.abort()
                            raise

                    with ThreadPoolExecutor(max_workers=4) as pool:
                        futures = [pool.submit(stress_worker, slot) for slot in range(4)]
                        for future in futures[:2]:
                            future.result()
                        done.set()
                        for future in futures[2:]:
                            future.result()

                    final_state = tuple(admin.kv_get_many(keys))
                    self.assertIn(final_state, valid_states)
                    expected_final[profile] = final_state

            self.assertEqual(fx.restart(), 0)
            for profile in _PROFILES:
                self.assertEqual(tuple(fx.client(profile, "reader").kv_get_many(keys)), expected_final[profile])

    def test_reclaim_and_restart_preserve_atomic_kv_batches(self):
        binary = bytes(range(256))
        with _fixture_with_limits(data_log_bytes=256 * 1024) as fx:
            ord_admin = fx.client("ordinary", "admin")
            eco_admin = fx.client("economy", "admin")

            for profile in _PROFILES:
                admin = fx.client(profile, "admin")
                scoped_writer = fx.client(profile, "scoped-writer")
                admin.kv_put("app/ro/keep", b"\x99readonly")
                self.assertIsNone(scoped_writer.kv_put_many([
                    ("app/bin", b"\x00\x01v1"),
                    ("app/empty", b""),
                    ("app/binary", binary),
                    ("ingest/wo-1", b"ingest-v1"),
                ]))
                self.assertIsNone(scoped_writer.kv_put_many([
                    ("app/bin", b"\x00\x02v2"),
                    ("app/added", b"added-v1"),
                    ("ingest/wo-2", b"ingest-v2"),
                ]))
                # Rejected batches must leave existing atomic state untouched.
                self.assert_server_error(
                    "forbidden",
                    lambda s=scoped_writer: s.kv_put_many([("app/bin", b"bad"), ("app/ro/keep", b"bad")]),
                )
                self.assert_server_error(
                    "invalid_operation",
                    lambda s=scoped_writer: s.request({
                        "op": "kv_put_many",
                        "entries": [
                            {"key": "app/bin", "value_hex": "dead"},
                            {"key": "app/never", "value_hex": "ZZ"},
                        ],
                    }),
                )

            # Generate economy churn with atomic batches, then reclaim.
            eco_writer = fx.client("economy", "writer")
            for round_byte in (0, 1, 2):
                self.assertIsNone(eco_writer.kv_put_many([
                    (f"churn/{idx}", bytes([round_byte]) * 128)
                    for idx in range(_CHURN_COUNT)
                ]))
            for idx in range(0, _CHURN_COUNT, 2):
                eco_writer.kv_delete(f"churn/{idx}")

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

            # Verify economy batch state after reclaim, reject invalid batches, and apply post-reclaim batch.
            eco_scoped = fx.client("economy", "scoped-writer")
            self.assertEqual(
                eco_admin.kv_get_many([
                    "app/bin", "app/empty", "app/binary", "app/added",
                    "app/ro/keep", "app/never", "ingest/wo-1", "ingest/wo-2",
                ]),
                [b"\x00\x02v2", b"", binary, b"added-v1", b"\x99readonly", None, b"ingest-v1", b"ingest-v2"],
            )
            self.assertEqual(
                eco_admin.kv_keys("app/")["keys"],
                ["app/added", "app/bin", "app/binary", "app/empty", "app/ro/keep"],
            )
            for idx in range(_CHURN_COUNT):
                want = None if idx % 2 == 0 else bytes([2]) * 128
                self.assertEqual(eco_admin.kv_get(f"churn/{idx}"), want)

            self.assert_server_error(
                "forbidden",
                lambda: eco_scoped.kv_put_many([("app/bin", b"bad"), ("outside/bad", b"bad")]),
            )
            self.assertIsNone(eco_scoped.kv_put_many([
                ("app/bin", b"\x00\x03v3"),
                ("app/post-reclaim", b"\x10\x20"),
                ("ingest/post-reclaim", b"\x30\x40"),
            ]))

            # Clean restart and verify durability and post-restart atomic batches on both profiles.
            self.assertEqual(fx.restart(), 0, "server did not drain cleanly before restart")

            expected_bin = {"ordinary": b"\x00\x02v2", "economy": b"\x00\x03v3"}
            for profile in _PROFILES:
                with self.subTest(after_restart=profile):
                    admin = fx.client(profile, "admin")
                    scoped = fx.client(profile, "scoped-writer")

                    self.assertEqual(
                        admin.kv_get_many([
                            "app/bin", "app/empty", "app/binary", "app/added",
                            "app/ro/keep", "app/never", "ingest/wo-1", "ingest/wo-2",
                        ]),
                        [
                            expected_bin[profile], b"", binary, b"added-v1",
                            b"\x99readonly", None, b"ingest-v1", b"ingest-v2",
                        ],
                    )
                    if profile == "economy":
                        self.assertEqual(
                            admin.kv_get_many(["app/post-reclaim", "ingest/post-reclaim"]),
                            [b"\x10\x20", b"\x30\x40"],
                        )
                        for idx in range(_CHURN_COUNT):
                            want = None if idx % 2 == 0 else bytes([2]) * 128
                            self.assertEqual(admin.kv_get(f"churn/{idx}"), want)

                    # Refused batches remain atomic after restart.
                    self.assert_server_error(
                        "forbidden",
                        lambda s=scoped: s.kv_put_many([("app/bin", b"x"), ("app/ro/keep", b"x")]),
                    )
                    self.assert_server_error(
                        "invalid_operation",
                        lambda s=scoped: s.request({
                            "op": "kv_put_many",
                            "entries": [{"key": "app/bin", "value_hex": "0"}],
                        }),
                    )

                    # Fresh post-restart SDK and raw atomic batches succeed.
                    with scoped.open_session() as session:
                        self.assertIsNone(session.kv_put_many([
                            ("app/bin", b"\x00\x04v4"),
                            ("app/empty", b"\xde\xad"),
                        ]))
                        self.assertIsNone(session.request({
                            "op": "kv_put_many",
                            "entries": [
                                {"key": "app/empty", "value_hex": ""},
                                {"key": "ingest/restarted", "value_hex": "beaf"},
                            ],
                        }))

                    self.assertEqual(
                        admin.kv_get_many(["app/bin", "app/empty", "ingest/restarted"]),
                        [b"\x00\x04v4", b"", bytes.fromhex("beaf")],
                    )
                    expected_keys = ["app/added", "app/bin", "app/binary", "app/empty"]
                    if profile == "economy":
                        expected_keys.append("app/post-reclaim")
                    expected_keys.append("app/ro/keep")
                    self.assertEqual(admin.kv_keys("app/")["keys"], expected_keys)

            self.assertEqual(fx._stop_process(fx.process), 0, "restarted server did not drain cleanly")


if __name__ == "__main__":
    unittest.main()

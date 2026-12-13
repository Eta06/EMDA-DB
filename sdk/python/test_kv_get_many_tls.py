"""Exercise ordered multi-key reads over hybrid TLS on both storage profiles."""

import json
import unittest

from emda_db import ServerError
from test_conditional_kv import _PROFILES, _ServerFixture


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

    def test_full_page_of_maximum_byte_keys(self):
        # Include the storage tag and NUL inside every key. Only the final
        # two bytes distinguish the 64 entries in this 65,536-byte page.
        prefix = "K\x00K" + "é" * 509
        keys = [prefix + f"{i:02d}" for i in range(64)]
        self.assertTrue(all(len(key.encode()) == 1023 for key in keys))
        # Leave holes to check missing entries and stay within the fixture's 64 KiB log.
        values = [None if i % 3 == 1 else bytes([i]) for i in range(64)]
        with _ServerFixture() as fx:
            for profile in _PROFILES:
                with self.subTest(profile=profile), fx.client(profile, "admin").open_session() as session:
                    for key, value in zip(keys, values):
                        if value is not None:
                            session.kv_put(key, value)
                    self.assertEqual(session.kv_get_many(keys[::-1]), values[::-1])
                    mixed = [keys[-1], "K", "\x00", keys[0], "K\x00K", keys[-1]]
                    self.assertEqual(session.kv_get_many(mixed), [values[-1], None, None, values[0], None, values[-1]])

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

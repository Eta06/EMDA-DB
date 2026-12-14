"""Atomic insert lab. No services or Docker required."""
from contextlib import redirect_stderr
from io import StringIO
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from . import adapters
from .atomic import cpu_sample, measure
from .errors import ExecutionError
from .test_docker_lab import options


class AtomicTest(unittest.TestCase):
    def test_shape(self):
        for engine, extra in (("mongodb", []), ("sqlite", ["--clients", "2"]),
                              ("ordinary", ["--ops", "17"]), ("redis", ["--hot-set"]),
                              ("postgres", ["--rounds", "2"]), ("economy", ["--ops", "0"])):
            with self.subTest(engine=engine), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                options(engine, "--atomic-width", "16", "--ops", "64", "--preload", "0", *extra)
        self.assertEqual(options("postgres", "--atomic-width", "4", "--preload", "0").atomic_width, 4)

    def test_emda_width_64_matches_sdk_frame_boundary(self):
        from sdk.python import emda_db

        args = ("--atomic-width", "64", "--ops", "64", "--preload", "0", "--value-bytes")
        client = object.__new__(emda_db.Client)
        client._project = "kvbench-disposable-test"
        client._credential = "owner"
        client._token = "0" * 64

        def frame(size):
            rows = [(f"kvbench_disposable_trial_r0:k{i:07}", bytes(size)) for i in range(64)]
            return client._encode_request(emda_db._kv_put_many_operation(rows), None)

        self.assertEqual(len(frame(2015)), 4 + 4158 + 128 * 2015)
        with self.assertRaises(ValueError):
            frame(2016)
        for profile in ("ordinary", "economy"):
            self.assertEqual(options(profile, *args, "2015").value_bytes, 2015)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                options(profile, *args, "2016")
        self.assertEqual(options("sqlite", *args, "4096").value_bytes, 4096)

    def test_sqlite_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "kvbench_disposable_trial"
            folder.mkdir()
            adapter = adapters.SqliteAdapter(db_dir=folder, disposable=True)
            result = measure(adapter, 64, 64, 16)
            self.assertEqual(result["verified"], 80)
            self.assertEqual(len(result["commit_ns"]), 4)
            self.assertEqual(result["p99_us"], max(result["commit_ns"]) / 1000)
            self.assertEqual(result["digest_sha256"],
                             "f6fd8da95b273b81bb969aa29580e1398a3177e96a606691e8477e9f33bff5c1")

    def test_cpu_bounds_exclude_warmup_and_verification(self):
        events = []
        adapter = MagicMock(engine="sqlite")
        values = {}

        def write(entries):
            events.append("put")
            values.update(entries)

        def sample():
            events.append("sample")
            return {"client": len(events)}

        def read(key):
            events.append("get")
            return values[key]

        adapter.open_worker.return_value.put_many.side_effect = write
        adapter.reopen_for_verification.return_value.get.side_effect = read
        result = measure(adapter, 4, 64, 2, sample_cpu=sample)
        self.assertEqual(events, ["put", "sample", "put", "put", "sample"] + ["get"] * 6)
        self.assertEqual(result["write_cpu_us"], {"before": {"client": 2}, "after": {"client": 5}})
        for end in ({"client": 1}, {"server": 5}):
            with self.assertRaisesRegex(ValueError, "CPU counters"):
                measure(adapter, 4, 64, 2, sample_cpu=iter([{"client": 2}, end]).__next__)

    def test_cpu_sources(self):
        with patch.object(Path, "read_text", autospec=True,
                          side_effect=["usage_usec 11", "usage_usec 12", "user_usec 1\nusage_usec 34"]) as read:
            self.assertEqual(cpu_sample(True), {"client": 11})
            self.assertEqual(cpu_sample(False), {"client": 12, "server": 34})
            self.assertEqual([str(c.args[0]) for c in read.call_args_list],
                             ["/sys/fs/cgroup/cpu.stat"] * 2 + ["/worker-cpu.stat"])

    def test_sqlite_failed_statement_rolls_back_all_rows(self):
        db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v BLOB CHECK(length(v) <= 1))")
        worker = adapters._SqliteWorker(db)
        worker.put("a", b"1")
        with self.assertRaises(sqlite3.IntegrityError):
            worker.put_many([("a", b"2"), ("b", b""), ("c", b"xx")])
        self.assertEqual(worker.get("a"), b"1")
        self.assertIsNone(worker.get("b"))

    def test_readback_is_mandatory(self):
        adapter = MagicMock(engine="sqlite")
        adapter.reopen_for_verification.return_value.get.return_value = None
        with self.assertRaisesRegex(ValueError, "readback mismatch"):
            measure(adapter, 16, 64, 16)
        adapter.open_worker.return_value.close.assert_called_once()
        adapter.reopen_for_verification.return_value.close.assert_called_once()

    def test_ack_and_single_call(self):
        entries = [("a", b""), ("b", b"b")]
        redis = MagicMock()
        redis.mset.return_value = False
        with self.assertRaises(ExecutionError):
            adapters._RedisWorker(redis, b"p:").put_many(entries)
        redis.mset.assert_called_once_with({b"p:a": b"", b"p:b": b"b"})
        db = MagicMock()
        db.execute.return_value.rowcount = 1
        with self.assertRaises(ExecutionError):
            adapters._PostgresWorker(db, "kv").put_many(entries)
        db.execute.assert_called_once()
        self.assertEqual(db.execute.call_args.args[0].count("%s"), 4)
        self.assertEqual(db.execute.call_args.args[1], ["a", b"", "b", b"b"])
        client = MagicMock()
        worker = adapters._EmdaWorker(client=client, prefix="p:", use_session=True,
                                      max_session_requests=4)
        worker.put_many(entries)
        client.open_session.return_value.kv_put_many.assert_called_once_with([("p:a", b""), ("p:b", b"b")])

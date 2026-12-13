"""Atomic insert lab. No services or Docker required."""
from contextlib import redirect_stderr
from io import StringIO
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from . import adapters
from .atomic import measure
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

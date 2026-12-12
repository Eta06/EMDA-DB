"""Offline contract tests and local SQLite end-to-end tests for kv_competitors.

Never connects to existing/external services. Exercises:
- Deterministic workload generation and independent ReferenceModel verification.
- Strict disposable isolation rules across all 5 engines.
- Durability and transport verification contracts (including Redis AOF always).
- No silent retries and no silent skipping on missing drivers or worker errors.
- Local SQLite 1-client and N-client runs, repeatability, reopen verification,
  and JSON result + version metadata schema.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

# Support running directly via `python3 -m unittest scripts/benchmarks/kv_competitors/test_kv_competitors.py`
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.benchmarks.kv_competitors import (
    ConfigurationError,
    CorrectnessError,
    EmdaAdapter,
    ExecutionError,
    IsolationError,
    KvAdapter,
    KvWorker,
    MissingDependencyError,
    MongoAdapter,
    OpWeights,
    PostgresAdapter,
    RedisAdapter,
    ReferenceModel,
    SCHEMA_VERSION,
    SqliteAdapter,
    WorkloadSpec,
    generate_workload,
    run_benchmark,
)
from scripts.benchmarks.kv_competitors.adapters import _load_emda_sdk
from scripts.benchmarks.kv_competitors.cli import main as cli_main
from scripts.benchmarks.kv_competitors.stats import summarize_latencies_ns
from scripts.benchmarks.kv_competitors.workload import Operation


# ---------------------------------------------------------------------------
# Offline Mock Drivers (zero sockets, strictly in-memory)
# ---------------------------------------------------------------------------

class _MockRedisServer:
    def __init__(self, config: Dict[str, str], initial_keys: Optional[Dict[bytes, bytes]] = None) -> None:
        self.config = dict(config)
        self.data: Dict[bytes, bytes] = dict(initial_keys or {})
        self.lock = threading.Lock()
        self.connect_kwargs: List[Dict[str, Any]] = []
        self.fail_next_set: Optional[Exception] = None
        self.set_calls = 0


class _MockRedisClient:
    def __init__(self, server: _MockRedisServer) -> None:
        self._server = server
        self.closed = False

    def ping(self) -> bool:
        return True

    def config_get(self, key: str) -> Dict[str, str]:
        if key in self._server.config:
            return {key: self._server.config[key]}
        return {}

    def info(self, section: str) -> Dict[str, str]:
        return {"redis_version": "8.2.0-mock"}

    def scan(self, cursor: int = 0, match: bytes = b"*", count: int = 100) -> Tuple[int, List[bytes]]:
        prefix = match[:-1] if match.endswith(b"*") else match
        with self._server.lock:
            keys = sorted(k for k in self._server.data if k.startswith(prefix))
        return 0, keys

    def get(self, key: bytes) -> Optional[bytes]:
        with self._server.lock:
            return self._server.data.get(key)

    def set(self, key: bytes, value: bytes) -> bool:
        with self._server.lock:
            self._server.set_calls += 1
            if self._server.fail_next_set is not None:
                exc = self._server.fail_next_set
                self._server.fail_next_set = None
                raise exc
            self._server.data[key] = bytes(value)
            return True

    def delete(self, *keys: bytes) -> int:
        deleted = 0
        with self._server.lock:
            for key in keys:
                if key in self._server.data:
                    del self._server.data[key]
                    deleted += 1
        return deleted

    def close(self) -> None:
        self.closed = True


class _MockRedisDriver:
    __version__ = "6.4.0-mock"

    class backoff:
        class NoBackoff:
            pass

    class retry:
        class Retry:
            def __init__(self, backoff: Any, retries: int) -> None:
                self.backoff = backoff
                self.retries = retries

    def __init__(self, server: _MockRedisServer) -> None:
        self._server = server

    def Redis(self, **kwargs: Any) -> _MockRedisClient:
        self._server.connect_kwargs.append(kwargs)
        return _MockRedisClient(self._server)


class _MockPgServer:
    def __init__(self, settings: Dict[str, str], existing_tables: Optional[set] = None) -> None:
        self.settings = dict(settings)
        self.tables: Dict[str, Dict[str, bytes]] = {t: {} for t in (existing_tables or set())}
        self.lock = threading.Lock()
        self.connect_kwargs: List[Dict[str, Any]] = []


class _MockCursor:
    def __init__(self, row: Optional[Tuple[Any, ...]]) -> None:
        self._row = row

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        return self._row


class _MockPgConn:
    def __init__(self, server: _MockPgServer) -> None:
        self._server = server
        self._session_sync_commit = server.settings["synchronous_commit"]
        self.closed = False

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> _MockCursor:
        sql_clean = " ".join(sql.strip().split())
        if sql_clean == "SHOW server_version":
            return _MockCursor(("18.0-mock",))
        if sql_clean == "SHOW fsync":
            return _MockCursor((self._server.settings["fsync"],))
        if sql_clean == "SHOW full_page_writes":
            return _MockCursor((self._server.settings["full_page_writes"],))
        if sql_clean == "SHOW wal_level":
            return _MockCursor((self._server.settings["wal_level"],))
        if sql_clean == "SHOW synchronous_commit":
            return _MockCursor((self._session_sync_commit,))
        if sql_clean == "SET synchronous_commit = off":
            self._session_sync_commit = "off"
            return _MockCursor(None)
        if sql_clean == "SELECT to_regclass(%s)":
            table = params[0]
            with self._server.lock:
                return _MockCursor((table if table in self._server.tables else None,))
        if sql_clean.startswith("CREATE TABLE "):
            table = sql_clean.split()[2]
            with self._server.lock:
                self._server.tables[table] = {}
            return _MockCursor(None)
        if sql_clean.startswith("DROP TABLE IF EXISTS "):
            table = sql_clean.split()[4]
            with self._server.lock:
                self._server.tables.pop(table, None)
            return _MockCursor(None)
        if sql_clean.startswith("SELECT v FROM "):
            table = sql_clean.split()[3]
            with self._server.lock:
                val = self._server.tables[table].get(params[0])
            return _MockCursor(None if val is None else (val,))
        if sql_clean.startswith("INSERT INTO "):
            table = sql_clean.split()[2]
            with self._server.lock:
                self._server.tables[table][params[0]] = bytes(params[1])
            return _MockCursor(None)
        if sql_clean.startswith("DELETE FROM "):
            table = sql_clean.split()[2]
            with self._server.lock:
                self._server.tables[table].pop(params[0], None)
            return _MockCursor(None)
        raise AssertionError(f"unexpected SQL in mock: {sql_clean}")

    def close(self) -> None:
        self.closed = True


class _MockPgDriver:
    __version__ = "3.3.7-mock"

    def __init__(self, server: _MockPgServer) -> None:
        self._server = server

    def connect(self, **kwargs: Any) -> _MockPgConn:
        self._server.connect_kwargs.append(kwargs)
        return _MockPgConn(self._server)


class _MockMongoWriteConcern:
    def __init__(self, w: Any = 1, j: bool = False, wtimeout: Optional[int] = None) -> None:
        self.document = {"w": w, "j": j, "wtimeout": wtimeout}


class _MockMongoResult:
    def __init__(self, acknowledged: bool = True) -> None:
        self.acknowledged = acknowledged


class _MockMongoServer:
    def __init__(self, initial_docs: Optional[Dict[Tuple[str, str], Dict[str, bytes]]] = None) -> None:
        self.collections: Dict[Tuple[str, str], Dict[str, bytes]] = {
            k: dict(v) for k, v in (initial_docs or {}).items()
        }
        self.lock = threading.Lock()
        self.connect_kwargs: List[Dict[str, Any]] = []


class _MockMongoCollection:
    def __init__(self, server: _MockMongoServer, db_name: str, coll_name: str, wc: _MockMongoWriteConcern) -> None:
        self._server = server
        self._key = (db_name, coll_name)
        self.write_concern = wc

    def count_documents(self, filt: Dict[str, Any], limit: int = 0) -> int:
        with self._server.lock:
            count = len(self._server.collections.get(self._key, {}))
        return min(count, limit) if limit else count

    def find_one(self, filt: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        key = filt["_id"]
        with self._server.lock:
            val = self._server.collections.get(self._key, {}).get(key)
        return None if val is None else {"_id": key, "v": val}

    def replace_one(self, filt: Dict[str, Any], doc: Dict[str, Any], upsert: bool = False) -> _MockMongoResult:
        with self._server.lock:
            bucket = self._server.collections.setdefault(self._key, {})
            bucket[filt["_id"]] = bytes(doc["v"])
        return _MockMongoResult(True)

    def delete_one(self, filt: Dict[str, Any]) -> _MockMongoResult:
        with self._server.lock:
            self._server.collections.get(self._key, {}).pop(filt["_id"], None)
        return _MockMongoResult(True)


class _MockMongoDb:
    def __init__(self, server: _MockMongoServer, name: str) -> None:
        self._server = server
        self._name = name

    def get_collection(self, name: str, write_concern: _MockMongoWriteConcern) -> _MockMongoCollection:
        return _MockMongoCollection(self._server, self._name, name, write_concern)

    def drop_collection(self, name: str) -> None:
        with self._server.lock:
            self._server.collections.pop((self._name, name), None)


class _MockMongoClient:
    def __init__(self, server: _MockMongoServer, retry_writes: bool, retry_reads: bool) -> None:
        self._server = server
        self.options = type("_Opts", (), {"retry_writes": retry_writes, "retry_reads": retry_reads})()
        self.admin = type("_Admin", (), {"command": lambda _self, cmd: {"ok": 1}})()
        self.closed = False

    def server_info(self) -> Dict[str, str]:
        return {"version": "8.0.0-mock"}

    def __getitem__(self, db_name: str) -> _MockMongoDb:
        return _MockMongoDb(self._server, db_name)

    def close(self) -> None:
        self.closed = True


class _MockMongoDriver:
    __version__ = "4.15.5-mock"
    WriteConcern = _MockMongoWriteConcern

    def __init__(self, server: _MockMongoServer, *, force_retry_writes: Optional[bool] = None) -> None:
        self._server = server
        self._force_retry_writes = force_retry_writes

    def MongoClient(self, **kwargs: Any) -> _MockMongoClient:
        self._server.connect_kwargs.append(kwargs)
        rw = kwargs.get("retryWrites", True)
        if self._force_retry_writes is not None:
            rw = self._force_retry_writes
        return _MockMongoClient(self._server, rw, kwargs.get("retryReads", True))


class _MockEmdaServer:
    def __init__(self, initial_keys: Optional[Dict[str, bytes]] = None) -> None:
        self.data: Dict[str, bytes] = dict(initial_keys or {})
        self.lock = threading.Lock()
        self.sessions_opened = 0
        self.request_calls = 0


class _MockEmdaSession:
    def __init__(self, server: _MockEmdaServer, max_reqs: int) -> None:
        self._server = server
        self._remaining = max_reqs
        self.closed = False

    def _consume(self) -> None:
        if self.closed or self._remaining <= 0:
            raise RuntimeError("session exhausted or closed")
        self._remaining -= 1
        with self._server.lock:
            self._server.request_calls += 1

    def kv_get(self, key: str, *, kv_layout: Optional[str] = None) -> Optional[bytes]:
        self._consume()
        with self._server.lock:
            return self._server.data.get(key)

    def kv_put(self, key: str, value: bytes, *, kv_layout: Optional[str] = None) -> None:
        self._consume()
        with self._server.lock:
            self._server.data[key] = bytes(value)

    def kv_delete(self, key: str, *, kv_layout: Optional[str] = None) -> None:
        self._consume()
        with self._server.lock:
            self._server.data.pop(key, None)

    def close(self) -> None:
        self.closed = True


class _MockEmdaSdk:
    PROTOCOL_VERSION = 1
    _GROUP = "X25519MLKEM768"
    _CIPHER = "TLS_AES_256_GCM_SHA384"
    _SESSION_ALPN = "emda-session-v1"

    def __init__(self, server: _MockEmdaServer, *, max_session_requests: int = 8192) -> None:
        self._server = server
        self._MAX_SESSION_REQUESTS = max_session_requests
        self.client_kwargs: List[Dict[str, Any]] = []

    def Client(self, **kwargs: Any) -> Any:
        self.client_kwargs.append(kwargs)
        server = self._server
        max_reqs = self._MAX_SESSION_REQUESTS

        class _Client:
            def project_status(self) -> Dict[str, object]:
                return {"project": kwargs["project"], "state": "open", "version": "0.6.1-mock"}

            def kv_keys(self, prefix: str = "", after: Optional[str] = None, limit: int = 64) -> Dict[str, object]:
                with server.lock:
                    keys = sorted(k for k in server.data if k.startswith(prefix))
                if after is not None:
                    keys = [k for k in keys if k > after]
                page = keys[:limit]
                next_after = page[-1] if len(keys) > limit else None
                return {"keys": page, "next_after": next_after}

            def kv_get(self, key: str, *, kv_layout: Optional[str] = None) -> Optional[bytes]:
                with server.lock:
                    server.request_calls += 1
                    return server.data.get(key)

            def kv_put(self, key: str, value: bytes, *, kv_layout: Optional[str] = None) -> None:
                with server.lock:
                    server.request_calls += 1
                    server.data[key] = bytes(value)

            def kv_delete(self, key: str, *, kv_layout: Optional[str] = None) -> None:
                with server.lock:
                    server.request_calls += 1
                    server.data.pop(key, None)

            def open_session(self) -> _MockEmdaSession:
                with server.lock:
                    server.sessions_opened += 1
                return _MockEmdaSession(server, max_reqs)

        return _Client()


# ---------------------------------------------------------------------------
# 1. Workload Determinism & Independent ReferenceModel Tests
# ---------------------------------------------------------------------------

class WorkloadAndModelTests(unittest.TestCase):
    def test_replayed_preloads_match_materialized_plan_and_oracle(self):
        # Digests from the original tuple-backed generator at 0971c663.
        for count, digest in (
            (0, "40006fcd6302f224ce4e29bbaaf29c52e270a308e169b3655220c65d0f00124c"),
            (17, "95e70a8d6d285eda3fa3f4af570c400bae93e491a7d4d9fd33aeb2fbe2e0813d"),
            (32, "dfaa26618f71cbd3a0ea7235fd3e0ac7513af9312f0c9146964d1c8f036ae73f"),
        ):
            plan = generate_workload(WorkloadSpec(clients=3, preload_keys_per_client=count,
                                                   ops_per_client=90, hot_set=True, value_bytes=73))
            self.assertEqual(plan.digest_sha256, digest)
            materialized = replace(plan, clients=tuple(
                replace(c, preload_ops=tuple(c.preload_ops)) for c in plan.clients
            ))
            for original, saved in zip(plan.clients, materialized.clients):
                self.assertEqual(original.preload_ops[::-1], saved.preload_ops[::-1])
                with self.assertRaises(IndexError):
                    original.preload_ops[count]
            compact = ReferenceModel.compile(plan)
            eager = ReferenceModel.compile(materialized)
            self.assertEqual(compact, eager)
            for _ in range(2):  # final and reopen verification
                self.assertEqual(list(compact.final_live.items()), list(eager.final_live.items()))

    def test_hot_set_keeps_the_operation_mix_and_shifts_hits(self):
        options = dict(preload_keys_per_client=100, ops_per_client=3000,
                       weights=OpWeights(get=70, insert=0, overwrite=30, delete=0), miss_ratio=0)
        uniform = generate_workload(WorkloadSpec(**options))
        hot = generate_workload(WorkloadSpec(hot_set=True, **options))
        self.assertEqual(hot.op_counts, uniform.op_counts)
        self.assertNotEqual(hot.digest_sha256, uniform.digest_sha256)
        self.assertEqual(hot, generate_workload(hot.spec))
        keys = {op.key for op in hot.clients[0].preload_ops[:10]}
        hits = sum(op.key in keys for op in hot.clients[0].timed_ops)
        self.assertTrue(2600 < hits < 2800, hits)

    def test_workload_is_deterministic_and_identical_across_calls(self) -> None:
        spec = WorkloadSpec(
            name="balanced",
            seed=4242,
            clients=4,
            preload_keys_per_client=20,
            ops_per_client=100,
            value_bytes=64,
            weights=OpWeights(get=40, insert=20, overwrite=25, delete=15),
        )
        plan_a = generate_workload(spec)
        plan_b = generate_workload(spec)
        self.assertEqual(plan_a.digest_sha256, plan_b.digest_sha256)
        self.assertEqual(plan_a.op_counts, plan_b.op_counts)
        self.assertEqual(plan_a.clients, plan_b.clients)
        # All 4 operation kinds must be present.
        for op in ("get", "insert", "overwrite", "delete"):
            self.assertGreater(plan_a.op_counts[op], 0)

        oracle = ReferenceModel.compile(plan_a)
        self.assertEqual(oracle.preload_count, 80)
        self.assertEqual(oracle.timed_get_hits + oracle.timed_get_misses, plan_a.op_counts["get"])
        self.assertGreater(oracle.timed_get_hits, 0)
        self.assertGreater(oracle.timed_get_misses, 0)

    def test_different_seed_changes_digest(self) -> None:
        a = generate_workload(WorkloadSpec(seed=1, clients=1, preload_keys_per_client=5, ops_per_client=20))
        b = generate_workload(WorkloadSpec(seed=2, clients=1, preload_keys_per_client=5, ops_per_client=20))
        self.assertNotEqual(a.digest_sha256, b.digest_sha256)

    def test_reference_model_enforces_preconditions_and_partition_isolation(self) -> None:
        model = ReferenceModel()
        model.apply(Operation(seq=0, client_id=0, op="insert", key="c0000/k00000000", value=b"v1"))
        with self.assertRaisesRegex(ValueError, "already live"):
            model.apply(Operation(seq=1, client_id=0, op="insert", key="c0000/k00000000", value=b"v2"))
        with self.assertRaisesRegex(ValueError, "crossed client partitions"):
            model.apply(Operation(seq=2, client_id=1, op="get", key="c0000/k00000000"))
        model.apply(Operation(seq=3, client_id=0, op="delete", key="c0000/k00000000"))
        with self.assertRaisesRegex(ValueError, "not live"):
            model.apply(Operation(seq=4, client_id=0, op="overwrite", key="c0000/k00000000", value=b"v3"))
        with self.assertRaisesRegex(ValueError, "not live"):
            model.apply(Operation(seq=5, client_id=0, op="delete", key="c0000/k00000000"))

    def test_latency_percentiles_exact_nearest_rank(self) -> None:
        samples = [i * 1000 for i in range(1, 101)]  # 1us .. 100us
        stats = summarize_latencies_ns(samples)
        assert stats is not None
        self.assertEqual(stats["count"], 100)
        self.assertEqual(stats["min_us"], 1.0)
        self.assertEqual(stats["p50_us"], 50.0)
        self.assertEqual(stats["p95_us"], 95.0)
        self.assertEqual(stats["p99_us"], 99.0)
        self.assertEqual(stats["max_us"], 100.0)


# ---------------------------------------------------------------------------
# 2. Strict Isolation & Non-Silent Failure Tests
# ---------------------------------------------------------------------------

class IsolationAndFailureTests(unittest.TestCase):
    def test_refuses_without_disposable_opt_in(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kvbench_disposable_") as tmp:
            adapter = SqliteAdapter(db_dir=Path(tmp), disposable=False)
            with self.assertRaises(IsolationError):
                adapter.validate_isolation()

    def test_sqlite_rejects_non_disposable_path_and_preexisting_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="regular_dir_") as tmp:
            adapter = SqliteAdapter(db_dir=Path(tmp), disposable=True)
            with self.assertRaisesRegex(IsolationError, "kvbench_disposable_"):
                adapter.validate_isolation()

        with tempfile.TemporaryDirectory(prefix="kvbench_disposable_") as tmp:
            existing = Path(tmp) / "kvbench_disposable_round0.sqlite"
            existing.write_bytes(b"preexisting")
            adapter = SqliteAdapter(db_dir=Path(tmp), disposable=True)
            with self.assertRaisesRegex(IsolationError, "pre-existing"):
                adapter.validate_isolation()

    def test_sqlite_retained_rounds_and_cleanup_ownership(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kvbench_disposable_") as tmp:
            adapter = SqliteAdapter(db_dir=Path(tmp), disposable=True, cleanup=False)
            for i in range(2):
                adapter.prepare_round(i)
                self.assertFalse(adapter.cleanup_round(i))
            self.assertEqual(len(list(Path(tmp).glob("*.sqlite"))), 2)
        with tempfile.TemporaryDirectory(prefix="kvbench_disposable_") as tmp:
            adapter = SqliteAdapter(db_dir=Path(tmp), disposable=True)
            target = Path(tmp) / "kvbench_disposable_round0.sqlite"
            journal = Path(f"{target}-journal")
            journal.symlink_to(Path(tmp) / "missing")
            with self.assertRaises(IsolationError):
                adapter.prepare_round(0)
            journal.unlink()
            adapter.prepare_round(0)
            target.rename(target.with_suffix(".original"))
            target.write_bytes(b"foreign")
            with self.assertRaises(IsolationError):
                adapter.cleanup_round(0)
            self.assertEqual(target.read_bytes(), b"foreign")

    def test_network_engines_reject_ambient_defaults_and_bad_namespaces(self) -> None:
        with self.assertRaises(IsolationError):
            RedisAdapter(host=None, port=None, key_prefix="kvbench_disposable_x:", disposable=True).validate_isolation()
        with self.assertRaises(IsolationError):
            RedisAdapter(host="127.0.0.1", port=6379, key_prefix="prod:", disposable=True).validate_isolation()
        with self.assertRaises(IsolationError):
            PostgresAdapter(
                host="127.0.0.1", port=5432, database="postgres", user="u",
                table="kvbench_disposable_t", disposable=True,
            ).validate_isolation()
        with self.assertRaises(IsolationError):
            PostgresAdapter(
                host="127.0.0.1", port=5432, database="benchmark", user="u",
                table="users", disposable=True,
            ).validate_isolation()
        with self.assertRaises(IsolationError):
            MongoAdapter(
                host="127.0.0.1", port=27017, database="admin",
                collection="kvbench_disposable_c", disposable=True,
            ).validate_isolation()
        with self.assertRaises(IsolationError):
            EmdaAdapter(
                host="127.0.0.1", port=7443, server_name="localhost", ca_file="/tmp/ca.pem",
                project="prod-app", credential="op", token_env="EMDA_T",
                key_prefix="kvbench_disposable_x:", disposable=True,
            ).validate_isolation()

    def test_missing_optional_driver_fails_loudly_no_silent_skip(self) -> None:
        with mock.patch.dict(sys.modules, {"redis": None, "psycopg": None, "pymongo": None}):
            r = RedisAdapter(host="127.0.0.1", port=16379, key_prefix="kvbench_disposable_a:", disposable=True)
            with self.assertRaises(MissingDependencyError):
                r.prepare_round(0)
            p = PostgresAdapter(
                host="127.0.0.1", port=15432, database="benchmark", user="u",
                table="kvbench_disposable_a", disposable=True,
            )
            with self.assertRaises(MissingDependencyError):
                p.prepare_round(0)
            m = MongoAdapter(
                host="127.0.0.1", port=27018, database="kvbench_disposable_db",
                collection="kvbench_disposable_a", disposable=True,
            )
            with self.assertRaises(MissingDependencyError):
                m.prepare_round(0)


# ---------------------------------------------------------------------------
# 3. Offline Contract Tests for Redis, PostgreSQL, MongoDB, EMDA
# ---------------------------------------------------------------------------

class OfflineEngineContractTests(unittest.TestCase):
    def test_redis_aof_always_verified_and_mismatch_rejected(self) -> None:
        spec = WorkloadSpec(seed=7, clients=2, preload_keys_per_client=10, ops_per_client=40, value_bytes=32)

        # Rejects Redis server with appendfsync=everysec when aof_always requested!
        weak_server = _MockRedisServer({
            "appendonly": "yes",
            "appendfsync": "everysec",
            "no-appendfsync-on-rewrite": "no",
            "save": "",
        })
        weak_adapter = RedisAdapter(
            host="127.0.0.1", port=16379, key_prefix="kvbench_disposable_r1:",
            disposable=True, durability_mode="aof_always", _driver=_MockRedisDriver(weak_server),
        )
        with self.assertRaisesRegex(ConfigurationError, "appendfsync"):
            run_benchmark(weak_adapter, spec, rounds=1)

        # Rejects non-empty disposable prefix and does NOT delete pre-existing keys!
        prepopulated = _MockRedisServer(
            {"appendonly": "yes", "appendfsync": "always", "no-appendfsync-on-rewrite": "no", "save": ""},
            initial_keys={b"kvbench_disposable_r2_r0:stale": b"keepme"},
        )
        dirty_adapter = RedisAdapter(
            host="127.0.0.1", port=16379, key_prefix="kvbench_disposable_r2:",
            disposable=True, durability_mode="aof_always", _driver=_MockRedisDriver(prepopulated),
        )
        with self.assertRaisesRegex(IsolationError, "not empty"):
            run_benchmark(dirty_adapter, spec, rounds=1)
        self.assertIn(b"kvbench_disposable_r2_r0:stale", prepopulated.data)

        # Succeeds when AOF always matches and verifies no-retry config + cleanup!
        good_server = _MockRedisServer({
            "appendonly": "yes",
            "appendfsync": "always",
            "no-appendfsync-on-rewrite": "no",
            "save": "",
        })
        good_adapter = RedisAdapter(
            host="127.0.0.1", port=16379, key_prefix="kvbench_disposable_r3:",
            disposable=True, durability_mode="aof_always", _driver=_MockRedisDriver(good_server),
        )
        report = run_benchmark(good_adapter, spec, rounds=2)
        self.assertEqual(report["engine_profile"]["durability"]["mode"], "aof_always")
        self.assertTrue(report["engine_profile"]["durability"]["durable_per_write"])
        self.assertEqual(report["engine_profile"]["transport"]["kind"], "tcp_loopback")
        self.assertFalse(report["engine_profile"]["transport"]["encrypted"])
        self.assertEqual(good_server.data, {})  # cleaned up
        # Verify retries were explicitly set to 0
        self.assertTrue(all(kw["retry"].retries == 0 and kw["retry_on_timeout"] is False for kw in good_server.connect_kwargs))

    def test_redis_no_silent_retry_on_write_error(self) -> None:
        server = _MockRedisServer({
            "appendonly": "yes",
            "appendfsync": "always",
            "no-appendfsync-on-rewrite": "no",
            "save": "",
        })
        server.fail_next_set = RuntimeError("injected EIO")
        adapter = RedisAdapter(
            host="127.0.0.1", port=16379, key_prefix="kvbench_disposable_nr:",
            disposable=True, durability_mode="aof_always", _driver=_MockRedisDriver(server),
        )
        spec = WorkloadSpec(seed=1, clients=1, preload_keys_per_client=1, ops_per_client=5)
        with self.assertRaisesRegex(ExecutionError, "injected EIO"):
            run_benchmark(adapter, spec, rounds=1)
        self.assertEqual(server.set_calls, 1)

    def test_postgres_durability_verification_and_round_execution(self) -> None:
        spec = WorkloadSpec(seed=11, clients=2, preload_keys_per_client=10, ops_per_client=40, value_bytes=48)

        # Rejects synchronous_commit=off when durable mode is requested
        weak_pg = _MockPgServer({
            "fsync": "on", "synchronous_commit": "off", "full_page_writes": "on", "wal_level": "replica",
        })
        weak_adapter = PostgresAdapter(
            host="127.0.0.1", port=15432, database="benchmark", user="postgres",
            table="kvbench_disposable_pg1", disposable=True, durability_mode="durable",
            _driver=_MockPgDriver(weak_pg),
        )
        with self.assertRaisesRegex(ConfigurationError, "synchronous_commit"):
            run_benchmark(weak_adapter, spec, rounds=1)

        # Rejects pre-existing table
        existing_pg = _MockPgServer(
            {"fsync": "on", "synchronous_commit": "on", "full_page_writes": "on", "wal_level": "replica"},
            existing_tables={"kvbench_disposable_pg2_r0"},
        )
        dirty_adapter = PostgresAdapter(
            host="127.0.0.1", port=15432, database="benchmark", user="postgres",
            table="kvbench_disposable_pg2", disposable=True, durability_mode="durable",
            _driver=_MockPgDriver(existing_pg),
        )
        with self.assertRaisesRegex(IsolationError, "already exists"):
            run_benchmark(dirty_adapter, spec, rounds=1)
        self.assertIn("kvbench_disposable_pg2_r0", existing_pg.tables)

        # Durable run passes and cleans up table
        good_pg = _MockPgServer({
            "fsync": "on", "synchronous_commit": "on", "full_page_writes": "on", "wal_level": "replica",
        })
        adapter = PostgresAdapter(
            host="127.0.0.1", port=15432, database="benchmark", user="postgres",
            table="kvbench_disposable_pg3", disposable=True, durability_mode="durable",
            transport_mode="tls", _driver=_MockPgDriver(good_pg),
        )
        report = run_benchmark(adapter, spec, rounds=1)
        self.assertTrue(report["engine_profile"]["durability"]["durable_per_write"])
        self.assertEqual(report["engine_profile"]["transport"]["kind"], "tls_loopback")
        self.assertTrue(report["engine_profile"]["transport"]["encrypted"])
        self.assertEqual(good_pg.tables, {})

    def test_mongodb_write_concern_and_no_retries_contract(self) -> None:
        spec = WorkloadSpec(seed=13, clients=2, preload_keys_per_client=10, ops_per_client=40, value_bytes=48)

        # Rejects if driver leaves retryWrites enabled
        server = _MockMongoServer()
        bad_adapter = MongoAdapter(
            host="127.0.0.1", port=27018, database="kvbench_disposable_db",
            collection="kvbench_disposable_c1", disposable=True, durability_mode="journaled",
            _driver=_MockMongoDriver(server, force_retry_writes=True),
        )
        with self.assertRaisesRegex(ConfigurationError, "retryWrites"):
            run_benchmark(bad_adapter, spec, rounds=1)

        # Valid journaled run passes and cleans up
        good_server = _MockMongoServer()
        good_adapter = MongoAdapter(
            host="127.0.0.1", port=27018, database="kvbench_disposable_db",
            collection="kvbench_disposable_c2", disposable=True, durability_mode="journaled",
            _driver=_MockMongoDriver(good_server),
        )
        report = run_benchmark(good_adapter, spec, rounds=1)
        self.assertEqual(report["engine_profile"]["durability"]["mode"], "journaled")
        self.assertTrue(report["engine_profile"]["durability"]["durable_per_write"])
        self.assertEqual(report["engine_profile"]["durability"]["observed"]["write_concern"]["j"], True)
        self.assertEqual(good_server.collections, {})
        self.assertTrue(all(kw["retryWrites"] is False and kw["retryReads"] is False for kw in good_server.connect_kwargs))

    def test_emda_sdk_contract_session_and_per_request_and_no_secret_leak(self) -> None:
        # Also verify the real repository SDK module loads offline and exposes expected constants.
        real_sdk = _load_emda_sdk()
        self.assertEqual(real_sdk.PROTOCOL_VERSION, 1)
        self.assertTrue(hasattr(real_sdk, "Client"))
        self.assertTrue(hasattr(real_sdk, "Session"))

        spec = WorkloadSpec(seed=19, clients=2, preload_keys_per_client=8, ops_per_client=25, value_bytes=40)
        secret_token = "ab" * 32

        for transport_mode in ("tls_session", "tls_per_request"):
            server = _MockEmdaServer()
            # Small max_session_requests=12 exercises planned session rotation without retries.
            mock_sdk = _MockEmdaSdk(server, max_session_requests=12)
            adapter = EmdaAdapter(
                host="127.0.0.1", port=7443, server_name="localhost", ca_file="/tmp/ca.pem",
                project="kvbench-disposable-p1", credential="operator",
                token_env="TEST_EMDA_BENCH_TOKEN", key_prefix="kvbench_disposable_e1:",
                disposable=True, transport_mode=transport_mode, durability_mode="durable",
                _sdk_module=mock_sdk,
            )
            with mock.patch.dict(os.environ, {"TEST_EMDA_BENCH_TOKEN": secret_token}):
                report = run_benchmark(adapter, spec, rounds=1)
            encoded = json.dumps(report)
            self.assertNotIn(secret_token, encoded)
            self.assertTrue(report["engine_profile"]["transport"]["encrypted"])
            self.assertTrue(report["engine_profile"]["durability"]["durable_per_write"])
            self.assertEqual(server.data, {})  # cleaned up
            if transport_mode == "tls_session":
                self.assertGreater(server.sessions_opened, 2)
                self.assertEqual(
                    report["engine_profile"]["transport"]["connection_mode"],
                    "persistent_session_per_client",
                )
            else:
                self.assertEqual(server.sessions_opened, 0)
                self.assertEqual(
                    report["engine_profile"]["transport"]["connection_mode"],
                    "per_request_tls_handshake",
                )

        # Rejects non-empty disposable prefix and preserves existing keys
        dirty_server = _MockEmdaServer(initial_keys={"kvbench_disposable_e2_r0:existing": b"keep"})
        dirty_adapter = EmdaAdapter(
            host="127.0.0.1", port=7443, server_name="localhost", ca_file="/tmp/ca.pem",
            project="kvbench-disposable-p1", credential="operator",
            token_env="TEST_EMDA_BENCH_TOKEN", key_prefix="kvbench_disposable_e2:",
            disposable=True, transport_mode="tls_session", durability_mode="durable",
            _sdk_module=_MockEmdaSdk(dirty_server),
        )
        with mock.patch.dict(os.environ, {"TEST_EMDA_BENCH_TOKEN": secret_token}):
            with self.assertRaisesRegex(IsolationError, "not empty"):
                run_benchmark(dirty_adapter, spec, rounds=1)
        self.assertIn("kvbench_disposable_e2_r0:existing", dirty_server.data)


# ---------------------------------------------------------------------------
# 4. Correctness Mismatch Detection Tests
# ---------------------------------------------------------------------------

class _CorruptingWorker(KvWorker):
    def __init__(self, store: Dict[str, bytes], *, corrupt_get: bool = False, drop_delete: bool = False) -> None:
        self._store = store
        self._corrupt_get = corrupt_get
        self._drop_delete = drop_delete

    def get(self, key: str) -> Optional[bytes]:
        val = self._store.get(key)
        if self._corrupt_get and val is not None:
            return val[:-1] + bytes([val[-1] ^ 0xFF])
        return val

    def put(self, key: str, value: bytes) -> None:
        self._store[key] = value

    def delete(self, key: str) -> None:
        if not self._drop_delete:
            self._store.pop(key, None)

    def close(self) -> None:
        pass


class _CorruptingAdapter(KvAdapter):
    engine = "mock_faulty"

    def __init__(self, *, corrupt_get: bool = False, drop_delete: bool = False) -> None:
        super().__init__(durability_mode="mock", transport_mode="mock", disposable=True, cleanup=True)
        self._store: Dict[str, bytes] = {}
        self._corrupt_get = corrupt_get
        self._drop_delete = drop_delete

    def validate_isolation(self) -> None:
        pass

    def prepare_round(self, round_index: int) -> None:
        self._store.clear()

    def open_worker(self, client_id: int) -> KvWorker:
        return _CorruptingWorker(self._store, corrupt_get=self._corrupt_get, drop_delete=self._drop_delete)

    def open_verifier(self) -> KvWorker:
        return _CorruptingWorker(self._store, corrupt_get=False, drop_delete=False)

    def cleanup_round(self, round_index: int) -> bool:
        self._store.clear()
        return True

    def engine_profile(self) -> Dict[str, object]:
        return {"engine": self.engine}

    def isolation_metadata(self) -> Dict[str, object]:
        return {"disposable": True}


class CorrectnessDetectionTests(unittest.TestCase):
    def test_detects_corrupted_value_inline(self) -> None:
        spec = WorkloadSpec(seed=5, clients=1, preload_keys_per_client=5, ops_per_client=30)
        with self.assertRaisesRegex(CorrectnessError, "inline get mismatch"):
            run_benchmark(_CorruptingAdapter(corrupt_get=True), spec, rounds=1)

    def test_detects_zombie_deleted_key_in_final_verification(self) -> None:
        spec = WorkloadSpec(
            seed=5, clients=1, preload_keys_per_client=10, ops_per_client=20,
            weights=OpWeights(get=0, insert=0, overwrite=0, delete=10),
        )
        with self.assertRaisesRegex(CorrectnessError, "deleted key .* still present"):
            run_benchmark(_CorruptingAdapter(drop_delete=True), spec, rounds=1)


# ---------------------------------------------------------------------------
# 5. Live Local SQLite End-to-End Tests (1-client, N-client, Durability, CLI)
# ---------------------------------------------------------------------------

class LocalSqliteEndToEndTests(unittest.TestCase):
    def test_delete_mode_cleanup_and_unowned_sidecar_refusal(self):
        with tempfile.TemporaryDirectory(prefix="kvbench_disposable_cleanup_") as tmp:
            adapter = SqliteAdapter(db_dir=Path(tmp), disposable=True, durability_mode="delete_full")
            adapter.prepare_round(0)
            target = Path(tmp) / "kvbench_disposable_round0.sqlite"
            sidecar = Path(f"{target}-shm")
            sidecar.write_bytes(b"foreign")
            with self.assertRaises(IsolationError):
                adapter.cleanup_round(0)
            self.assertEqual(sidecar.read_bytes(), b"foreign")
            self.assertTrue(target.exists())
            sidecar.unlink()
            self.assertTrue(adapter.cleanup_round(0))
            self.assertEqual(list(Path(tmp).iterdir()), [])


    def test_sqlite_1_client_and_n_clients_wal_full_and_reopen_verified(self) -> None:
        for clients in (1, 4):
            with tempfile.TemporaryDirectory(prefix="kvbench_disposable_sqlite_") as tmp:
                spec = WorkloadSpec(
                    name="balanced",
                    seed=20261212,
                    clients=clients,
                    preload_keys_per_client=25,
                    ops_per_client=80,
                    value_bytes=128,
                )
                adapter = SqliteAdapter(
                    db_dir=Path(tmp),
                    disposable=True,
                    durability_mode="wal_full",
                    cleanup=False,
                )
                report = run_benchmark(adapter, spec, rounds=2)

                # Validate JSON serializability and required schema fields
                roundtripped = json.loads(json.dumps(report))
                self.assertEqual(roundtripped["schema_version"], SCHEMA_VERSION)
                self.assertEqual(roundtripped["status"], "ok")
                self.assertEqual(roundtripped["engine_profile"]["engine"], "sqlite")
                self.assertEqual(roundtripped["engine_profile"]["engine_version"], sqlite3.sqlite_version)
                self.assertEqual(roundtripped["engine_profile"]["transport"]["kind"], "embedded_in_process")
                self.assertTrue(roundtripped["engine_profile"]["durability"]["durable_per_write"])
                self.assertEqual(roundtripped["engine_profile"]["durability"]["observed"]["journal_mode"], "wal")
                self.assertEqual(roundtripped["engine_profile"]["durability"]["observed"]["synchronous"], 2)

                self.assertEqual(len(roundtripped["rounds"]), 2)
                for rnd in roundtripped["rounds"]:
                    self.assertGreater(rnd["throughput"]["wall_ops_per_sec"], 0.0)
                    overall = rnd["latency_us"]["overall"]
                    self.assertEqual(overall["count"], clients * 80)
                    self.assertLessEqual(overall["min_us"], overall["p50_us"])
                    self.assertLessEqual(overall["p50_us"], overall["p95_us"])
                    self.assertLessEqual(overall["p95_us"], overall["p99_us"])
                    self.assertLessEqual(overall["p99_us"], overall["max_us"])
                    self.assertTrue(rnd["correctness"]["reopen_storage_verified"])
                    self.assertEqual(rnd["correctness"]["mismatches"], 0)
                    self.assertFalse(rnd["cleanup_performed"])

                # Apple's SQLite can keep -wal and -shm after clean close.
                # The private temporary directory owns the entire fixture.
                self.assertEqual(len(list(Path(tmp).glob("*.sqlite"))), 2)

    def test_sqlite_distinguishes_durable_vs_relaxed_wal_normal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kvbench_disposable_modes_") as tmp:
            spec = WorkloadSpec(seed=99, clients=1, preload_keys_per_client=10, ops_per_client=30)
            full_report = run_benchmark(
                SqliteAdapter(db_dir=Path(tmp) / "full", disposable=True, cleanup=False, durability_mode="wal_full"),
                spec,
            )
            normal_report = run_benchmark(
                SqliteAdapter(db_dir=Path(tmp) / "normal", disposable=True, cleanup=False, durability_mode="wal_normal"),
                spec,
            )
            self.assertEqual(full_report["workload"]["digest_sha256"], normal_report["workload"]["digest_sha256"])
            self.assertTrue(full_report["engine_profile"]["durability"]["durable_per_write"])
            self.assertFalse(normal_report["engine_profile"]["durability"]["durable_per_write"])
            self.assertEqual(full_report["engine_profile"]["durability"]["observed"]["synchronous"], 2)
            self.assertEqual(normal_report["engine_profile"]["durability"]["observed"]["synchronous"], 1)

    def test_preload_timeout_rejected_before_setup(self):
        for limit in ("0", "-1", "86401"):
            with self.subTest(limit=limit), redirect_stderr(io.StringIO()) as output:
                result = cli_main(["run", "--engine", "sqlite", "--disposable-target",
                                   "--preload-timeout-seconds", limit])
                self.assertEqual(result, 2)
                self.assertIn("preload timeout", json.loads(output.getvalue())["message"])

    def test_cli_plan_and_sqlite_run_and_isolation_exit_codes(self) -> None:
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            rc = cli_main(["plan", "--clients", "2", "--preload-keys-per-client", "5", "--ops-per-client", "20"])
        self.assertEqual(rc, 0)
        plan_json = json.loads(buf_out.getvalue())
        self.assertEqual(plan_json["timed_total_ops"], 40)
        self.assertEqual(len(plan_json["digest_sha256"]), 64)

        # Missing --disposable-target exits with code 2 and JSON error on stderr
        with tempfile.TemporaryDirectory(prefix="kvbench_disposable_cli_") as tmp:
            buf_out, buf_err = io.StringIO(), io.StringIO()
            with redirect_stdout(buf_out), redirect_stderr(buf_err):
                rc = cli_main(["run", "--engine", "sqlite", "--db-dir", tmp, "--ops-per-client", "10"])
            self.assertEqual(rc, 2)
            err_json = json.loads(buf_err.getvalue())
            self.assertEqual(err_json["error_type"], "IsolationError")

            # Valid SQLite run writes JSON report and exits 0
            out_file = Path(tmp) / "report.json"
            buf_out, buf_err = io.StringIO(), io.StringIO()
            with redirect_stdout(buf_out), redirect_stderr(buf_err):
                rc = cli_main([
                    "run", "--engine", "sqlite", "--disposable-target",
                    "--db-dir", tmp, "--durability", "wal_full", "--keep-fixture",
                    "--clients", "2", "--rounds", "2",
                    "--preload-keys-per-client", "10", "--ops-per-client", "30",
                    "--output", str(out_file),
                ])
            self.assertEqual(rc, 0, buf_err.getvalue())
            written = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(written["status"], "ok")
            self.assertEqual(written["summary"]["rounds"], 2)


if __name__ == "__main__":
    unittest.main()

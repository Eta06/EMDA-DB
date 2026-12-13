import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
import economy_harbor_acceptance as harness  # noqa: E402


class _FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class ServerError(_FakeError):
    pass


class ConnectError(_FakeError):
    pass


class ResponseUnknownError(_FakeError):
    pass


class FakeClient:
    """In-memory mock of emda_db.Client supporting KV, documents, SQL, and scopes."""

    def __init__(self, backend, credential="owner"):
        self.backend = backend
        self.credential = credential

    def project_status(self):
        return self.backend.project_status()

    def document_create(self, collection, schema):
        assert self.credential == "owner"
        self.backend.schemas[collection] = schema
        self.backend.docs.setdefault(collection, {})

    def document_insert(self, collection, key, doc):
        if self.credential != "owner":
            raise ServerError("forbidden")
        if doc.get("rev", 0) > 1000 or not isinstance(doc.get("owner"), str):
            raise ServerError("invalid_operation")
        col = self.backend.docs[collection]
        if key in col:
            raise ServerError("invalid_operation")
        col[key] = doc

    def document_replace(self, collection, key, doc):
        if self.credential != "owner":
            raise ServerError("forbidden")
        if doc.get("rev", 0) > 1000 or not isinstance(doc.get("owner"), str):
            raise ServerError("invalid_operation")
        col = self.backend.docs[collection]
        if key not in col:
            raise ServerError("not_found")
        col[key] = doc

    def document_delete(self, collection, key):
        if self.credential != "owner":
            raise ServerError("forbidden")
        return self.backend.docs[collection].pop(key, None) is not None

    def document_get(self, collection, key):
        if self.credential not in ("owner", "doc-reader"):
            raise ServerError("forbidden")
        return self.backend.docs.get(collection, {}).get(key)

    def kv_put(self, key, value):
        if self.credential != "owner":
            raise ServerError("forbidden")
        self.backend.kv[key] = bytes(value)

    def kv_delete(self, key):
        if self.credential != "owner":
            raise ServerError("forbidden")
        self.backend.kv.pop(key, None)

    def kv_get(self, key):
        if self.credential not in ("owner", "kv-writer"):
            raise ServerError("forbidden")
        return self.backend.kv.get(key)

    def sql(self, statement, params=()):
        if self.credential != "owner":
            raise ServerError("forbidden")
        upper = statement.strip().upper()
        if upper.startswith("CREATE INDEX") or upper.startswith("DROP TABLE"):
            raise ServerError("invalid_operation")
        if upper.startswith("CREATE TABLE"):
            self.backend.sql_rows = {}
            return {"rows": 0}
        if upper.startswith("INSERT INTO"):
            k, rev, note = params
            if k in self.backend.sql_rows:
                raise ServerError("conflict")
            self.backend.sql_rows[k] = [k, rev, note]
            return {"rows": 1}
        if upper.startswith("UPDATE"):
            rev, note, k = params
            if k not in self.backend.sql_rows:
                return {"rows": 0}
            self.backend.sql_rows[k] = [k, rev, note]
            return {"rows": 1}
        if upper.startswith("DELETE FROM"):
            (k,) = params
            removed = self.backend.sql_rows.pop(k, None) is not None
            return {"rows": 1 if removed else 0}
        raise AssertionError(f"unexpected SQL write: {statement}")

    def sql_read(self, statement, params=()):
        upper = statement.strip().upper()
        if upper.startswith("DELETE "):
            raise ServerError("invalid_operation")
        if self.credential not in ("owner", "sql-reader"):
            raise ServerError("forbidden")
        if "COUNT(*)" in upper:
            return {"rows": [[len(self.backend.sql_rows)]]}
        if "WHERE K = ?" in upper:
            (k,) = params
            row = self.backend.sql_rows.get(k)
            return {"rows": [row] if row is not None else []}
        if "ORDER BY K" in upper:
            return {
                "rows": sorted(self.backend.sql_rows.values(), key=lambda row: row[0]),
            }
        raise AssertionError(f"unexpected SQL read: {statement}")


class FakeBackend:
    def __init__(self):
        self.kv = {}
        self.docs = {}
        self.schemas = {}
        self.sql_rows = {}

    def project_status(self):
        return {"storage": "open"}


class SessionTests(unittest.TestCase):
    def test_bulk_rotation_closes_sessions_without_retrying_a_failed_operation(self):
        opened, closed, seen = [], [], []

        class Client:
            def open_session(self):
                session = Client()
                opened.append(session)
                return session

            def close(self):
                closed.append(self)

        def action(client, i):
            seen.append((client, i))
            if i == 8191:
                raise ServerError("busy")

        result = harness.drive(Client, range(8193), action, sessions=True)
        self.assertEqual(result[-1], [8191])
        self.assertEqual(len(opened), 2)
        self.assertEqual(closed, opened)
        self.assertEqual(seen, [(opened[i // 8192], i) for i in range(8193)])


    def test_read_comparison_checks_partial_batches_and_refuses_mismatch(self):
        model = {i: bytes([i]) for i in range(11) if i % 3}
        snapshots = [{"pid": 20, "cpu_usage_usec": i * 1000,
                      "peak_mib": 5, "cpu_throttled_usec": 0} for i in range(9)]

        class Reader:
            def open_session(self):
                return self

            def close(self):
                pass

            def kv_get(self, key):
                return model.get(int(key, 16))

            def kv_get_many(self, keys):
                return [self.kv_get(k) for k in keys]

        def run():
            with (patch.object(harness.base, "MODEL", model),
                  patch.object(harness.base, "UNKNOWN", {}),
                  patch.object(harness, "cgroup_snapshot", side_effect=snapshots),
                  patch.object(harness, "AnonSampler")):
                return harness.compare_reads(Reader, harness.partition_keys(11, 2), None, 4)

        trials = run()
        self.assertEqual([t["calls"] for t in trials], [11, 4, 4, 11])
        self.assertEqual([t["verified_keys"] for t in trials], [11] * 4)
        self.assertEqual([t["worker_cpu_usec"] for t in trials], [1000] * 4)
        with patch.object(Reader, "kv_get_many", return_value=[]):
            failed = run()
        for trial in failed[1:3]:
            self.assertNotIn("verified_keys", trial)
            self.assertEqual(trial["errors"], {"ValueError:": 4})


class ParseArgsTests(unittest.TestCase):
    def base_argv(self):
        return [
            "--binary", "/tmp/emda-server",
            "--sdk", "/tmp/sdk",
            "--deploy", "/tmp/deploy",
            "--root", "/tmp/root",
        ]

    def test_worker_identity_is_explicit_and_never_falls_back(self):
        self.assertEqual(harness.parse_args(self.base_argv()).worker_identity, "rsa2048")
        for identity, algorithm in (("rsa2048", "rsa:2048"), ("p256", "ec"), ("mldsa65", "ML-DSA-65")):
            args = harness.parse_args([*self.base_argv(), "--worker-identity", identity])
            with patch.object(harness.subprocess, "run", side_effect=OSError) as run:
                with self.assertRaises(OSError):
                    harness.generate_cert("cert", "key", args.worker_identity)
                run.assert_called_once()
                command = run.call_args.args[0]
                self.assertEqual(command[command.index("-newkey") + 1], algorithm)
                if identity == "p256":
                    self.assertIn("ec_paramgen_curve:prime256v1", command)
                self.assertTrue(run.call_args.kwargs["check"])

    def test_auto_idle_seconds_default_absent_preserves_legacy_mode(self):
        args = harness.parse_args(self.base_argv())
        self.assertIsNone(args.auto_idle_seconds)

    def test_auto_idle_seconds_valid_and_bounds(self):
        args = harness.parse_args([*self.base_argv(), "--auto-idle-seconds", "5"])
        self.assertEqual(args.auto_idle_seconds, 5)
        for bad in ("0", "-1", "86401"):
            with self.assertRaises(SystemExit):
                harness.parse_args([*self.base_argv(), "--auto-idle-seconds", bad])


class ProcessAndIdleTests(unittest.TestCase):
    def _write_proc_entry(self, proc_root, pid, cmd_args):
        pid_dir = proc_root / str(pid)
        pid_dir.mkdir(parents=True)
        (pid_dir / "cmdline").write_bytes(b"\0".join(a.encode("utf-8") for a in cmd_args) + b"\0")

    def test_worker_pids_for_config_matches_exact_nul_arg(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_root = Path(tmp) / "proc"
            cfg = Path("/var/tmp/run1/worker.json")
            self._write_proc_entry(proc_root, 101, ["/var/tmp/run1/emda-server", "--single-project", str(cfg)])
            self._write_proc_entry(proc_root, 202, ["/var/tmp/run1/emda-server", "--single-project", f"{cfg}.bak"])
            self._write_proc_entry(proc_root, 303, ["python3", "other.py"])
            (proc_root / "self").mkdir()

            self.assertEqual(harness.worker_pids_for_config(cfg, proc_root=proc_root), [101])
            self.assertTrue(harness.pid_exists(101, proc_root=proc_root))
            self.assertFalse(harness.pid_exists(999, proc_root=proc_root))

    def test_wait_for_auto_idle_requires_unit_stopped_and_cgroup_and_process_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc_root = root / "proc"
            cgroup_path = root / "cgroup" / "emda-server-economy@atlas-1.service"
            cgroup_path.mkdir(parents=True)
            worker_cfg = root / "worker.json"
            self._write_proc_entry(proc_root, 4242, ["emda-server", "--single-project", str(worker_cfg)])

            states = [
                {"ActiveState": "active", "SubState": "running", "MainPID": "4242", "ExecMainStatus": "0", "ControlGroup": "/cg"},
                {"ActiveState": "deactivating", "SubState": "stop-sigterm", "MainPID": "4242", "ExecMainStatus": "0", "ControlGroup": "/cg"},
                # Unit reports inactive before cgroup/proc cleanup completes on the next tick.
                {"ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "ExecMainStatus": "0", "ControlGroup": ""},
                {"ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "ExecMainStatus": "0", "ControlGroup": ""},
            ]
            step = {"i": 0}

            def fake_props(_unit, *_props):
                idx = step["i"]
                step["i"] += 1
                if idx == 3:
                    cgroup_path.rmdir()
                    (proc_root / "4242" / "cmdline").unlink()
                    (proc_root / "4242").rmdir()
                return states[min(idx, len(states) - 1)]

            with patch.object(harness, "systemctl_props", side_effect=fake_props):
                result = harness.wait_for_auto_idle(
                    "emda-server-economy@atlas-1.service",
                    cgroup_path,
                    4242,
                    worker_cfg,
                    timeout_seconds=5,
                    poll_interval=0.01,
                    proc_root=proc_root,
                )

            self.assertFalse(result["timed_out"])
            self.assertEqual(result["active_state"], "inactive")
            self.assertEqual(result["stop_exit_status"], 0)
            self.assertTrue(result["cgroup_gone"])
            self.assertTrue(result["pid_gone"])
            self.assertEqual(result["matching_pids"], [])
            self.assertEqual(step["i"], 4)

    def test_wait_for_auto_idle_times_out_if_cgroup_remains(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc_root = root / "proc"
            proc_root.mkdir()
            cgroup_path = root / "cgroup"
            cgroup_path.mkdir()
            worker_cfg = root / "worker.json"

            props = {"ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "ExecMainStatus": "0", "ControlGroup": ""}
            with patch.object(harness, "systemctl_props", return_value=props):
                result = harness.wait_for_auto_idle(
                    "emda-server-economy@atlas-1.service",
                    cgroup_path,
                    4242,
                    worker_cfg,
                    timeout_seconds=0.03,
                    poll_interval=0.01,
                    proc_root=proc_root,
                )

            self.assertTrue(result["timed_out"])
            self.assertFalse(result["cgroup_gone"])


class ConcurrentAutoWakeTests(unittest.TestCase):
    def _setup_wake_env(self, tmp_dir, pids_after_wake, cgroup_pids, busy_first=False, err_first=False):
        root = Path(tmp_dir)
        proc_root = root / "proc"
        proc_root.mkdir()
        worker_cfg = root / "worker.json"
        for pid in pids_after_wake:
            pdir = proc_root / str(pid)
            pdir.mkdir()
            (pdir / "cmdline").write_bytes(b"emda-server\0--single-project\0" + str(worker_cfg).encode() + b"\0")
        cgroup_path = root / "cgroup" / "system.slice" / "emda.service"
        cgroup_path.mkdir(parents=True)
        (cgroup_path / "cgroup.procs").write_text("\n".join(str(p) for p in cgroup_pids) + ("\n" if cgroup_pids else ""))

        lock = threading.Lock()
        counter = {"n": 0}

        class WakeClient:
            def project_status(self):
                with lock:
                    idx = counter["n"]
                    counter["n"] += 1
                if busy_first and idx == 0:
                    raise ServerError("busy")
                if err_first and idx == 0:
                    raise ServerError("unavailable")
                return {"storage": "open", "in_flight": 0}

        return proc_root, worker_cfg, cgroup_path, lambda timeout=30: WakeClient()

    def test_concurrent_wake_proves_exactly_one_new_worker_and_records_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_root, worker_cfg, cgroup_path, make_client = self._setup_wake_env(
                tmp, pids_after_wake=[5555], cgroup_pids=[5555], busy_first=True
            )
            props = {
                "ActiveState": "active",
                "SubState": "running",
                "MainPID": "5555",
                "InvocationID": "inv-2",
                "ControlGroup": "",
            }
            with patch.object(harness, "systemctl_props", return_value=props):
                res = harness.concurrent_auto_wake(
                    make_client,
                    4,
                    "emda-server-economy@atlas-1.service",
                    cgroup_path,
                    worker_cfg,
                    pid_before_idle=1111,
                    invocation_before_idle="inv-1",
                    proc_root=proc_root,
                )

            self.assertEqual(res["ok"], 3)
            self.assertEqual(res["busy"], 1)
            self.assertEqual(res["errors"], {})
            self.assertTrue(res["exactly_one_new_worker"])
            self.assertEqual(res["pid_after_wake"], 5555)
            self.assertIsNotNone(res["timings_ms"]["p50"])

    def test_concurrent_wake_fails_worker_proof_when_multiple_workers_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_root, worker_cfg, cgroup_path, make_client = self._setup_wake_env(
                tmp, pids_after_wake=[5555, 6666], cgroup_pids=[5555, 6666], err_first=True
            )
            props = {
                "ActiveState": "active",
                "SubState": "running",
                "MainPID": "5555",
                "InvocationID": "inv-2",
                "ControlGroup": "",
            }
            with patch.object(harness, "systemctl_props", return_value=props):
                res = harness.concurrent_auto_wake(
                    make_client,
                    3,
                    "emda-server-economy@atlas-1.service",
                    cgroup_path,
                    worker_cfg,
                    pid_before_idle=1111,
                    invocation_before_idle="inv-1",
                    proc_root=proc_root,
                )

            self.assertFalse(res["exactly_one_new_worker"])
            self.assertEqual(res["errors"], {"ServerError:unavailable": 1})
            self.assertEqual(res["ok"], 2)


class SameNameSuiteAndFailuresTests(unittest.TestCase):
    def test_same_name_suite_end_to_end_with_mock_backend(self):
        backend = FakeBackend()
        tokens = {name: "aa" * 32 for name in harness.SAME_NAME_SCOPES}

        def make_client(timeout=15, credential="owner", token=None):
            return FakeClient(backend, credential=credential)

        suite = harness.SameNameSuite()
        setup = suite.setup_and_churn(make_client)
        self.assertNotIn("setup_error", setup)
        self.assertTrue(all(v["ok"] for v in setup["refusals"].values()), setup["refusals"])
        scoped = suite.check_scoped(make_client, tokens)
        self.assertTrue(all(v["ok"] for v in scoped.values()), scoped)
        verified = suite.verify(make_client)
        self.assertEqual(verified["mismatches"], 0, verified)
        self.assertEqual(verified["errors"], {})
        self.assertEqual(suite.outcomes["refused"], 0)
        self.assertEqual(suite.outcomes["unknown"], 0)
        self.assertGreater(suite.outcomes["acknowledged"], 0)

        # Mutate backend out-of-band and confirm verification catches mismatch.
        backend.sql_rows["same-0001"][1] = 999
        bad = suite.verify(make_client)
        self.assertGreater(bad["mismatches"], 0)

    def test_same_name_ack_model_handles_refused_and_unknown_outcomes(self):
        suite = harness.SameNameSuite()
        suite.record_write("kv", "k1", b"v1", lambda: None)
        self.assertEqual(suite.models["kv"]["k1"], b"v1")

        # Definite refusal leaves ACK model unchanged.
        def fail_limit():
            raise ServerError("limit")

        suite.record_write("kv", "k1", b"v2", fail_limit)
        self.assertEqual(suite.models["kv"]["k1"], b"v1")
        self.assertEqual(suite.outcomes["refused"], 1)

        # Unknown outcome keeps both old and attempted values acceptable.
        def fail_unknown():
            raise ResponseUnknownError("")

        suite.record_write("kv", "k1", b"v3", fail_unknown)
        self.assertEqual(suite.outcomes["unknown"], 1)
        self.assertEqual(suite.unknown["kv/k1"], [b"v1", b"v3"])

    @staticmethod
    def worker(pid):
        return {"pid": pid, "max_bytes": "67108864", "high_bytes": "62914560",
                "swap_max": "0", "cpu_max": "100000 100000", "tasks_max": "48",
                "nofile": ["512", "512"], "peak_mib": 64, "oom": 0, "oom_kill": 0}

    def test_worker_rejects_missing_stale_or_unbounded_evidence(self):
        self.assertIsNone(harness.check_worker(self.worker(10), 10))
        for missing in (None, {}, {"missing": "gone"}):
            self.assertEqual(harness.check_worker(missing, 10), "cgroup_missing")
        for field in self.worker(10):
            with self.subTest(missing=field):
                worker = self.worker(10)
                del worker[field]
                self.assertIsNotNone(harness.check_worker(worker, 10))
        for field, value, failure in (
            ("pid", 11, "cgroup_pid"), ("max_bytes", "max", "worker_limits"),
            ("swap_max", "max", "worker_limits"), ("tasks_max", "49", "worker_limits"),
            ("cpu_max", "max 100000", "worker_limits"), ("high_bytes", "max", "worker_limits"),
            ("nofile", ["512", "1024"], "worker_limits"), ("oom_kill", 1, "cgroup_oom"),
            ("oom", 1, "cgroup_oom"), ("peak_mib", 64.001, "cgroup_peak"),
            ("peak_mib", float("nan"), "cgroup_peak"),
        ):
            with self.subTest(field=field, value=value):
                self.assertEqual(harness.check_worker({**self.worker(10), field: value}, 10), failure)

    def idle_proof(self):
        before = {"inactive": True, "main_pid": 0, "started_us": 123,
                  "cgroup_gone": True, "matching_pids": []}
        return {"before": before, "checks": {
            name: {"code": "forbidden", "after": dict(before)}
            for name in ("batch", "document", "sql", "status", "usage", "wake", "reclaim")
        }}

    def test_idle_denials_require_every_refusal_and_unchanged_worker_state(self):
        self.assertTrue(harness.idle_denials_passed(self.idle_proof()))
        for field, value in (("inactive", False), ("main_pid", 42), ("started_us", 124),
                             ("matching_pids", [42]), ("cgroup_gone", False)):
            proof = self.idle_proof()
            proof["checks"]["sql"]["after"][field] = value
            self.assertFalse(harness.idle_denials_passed(proof))
        for code in ("busy", "unexpected_success", "unauthorized", "invalid_operation"):
            proof = self.idle_proof()
            proof["checks"]["wake"]["code"] = code
            self.assertFalse(harness.idle_denials_passed(proof))
        proof = self.idle_proof()
        del proof["checks"]["reclaim"]
        self.assertFalse(harness.idle_denials_passed(proof))

    def test_linux_idle_denial_report(self):
        path = (Path(__file__).resolve().parents[2] / "benchmarks/results"
                / "2026-12-13-harbor-idle-grants/report.json")
        report = json.loads(path.read_text())
        self.assertEqual(harness.evaluate_failures(report, report["write_outcomes"], True), [])
        self.assertEqual(report["auto_wake"]["ok"], 8)
        self.assertEqual(report["write_outcomes"]["acknowledged"], 8206)
        self.assertEqual(report["verify"]["calls"], 4103)

    def test_old_worker_report_lacks_idle_denial_evidence(self):
        path = (Path(__file__).resolve().parents[2] / "benchmarks/results"
                / "2026-12-13-harbor-worker-limits/sessions.json")
        report = json.loads(path.read_text())
        self.assertEqual(harness.evaluate_failures(report, report["write_outcomes"], True),
                         ["idle_denials_unverified"])
        self.assertEqual(report["auto_wake"]["ok"], 8)
        for phase in ("grow", "churn", "verify"):
            self.assertEqual(report[phase]["calls"], 20003)
            self.assertEqual(report[phase]["errors"], {})
        self.assertEqual(report["write_outcomes"],
                         {"acknowledged": 40006, "refused": 0, "unknown": 0})

    def test_partitions_cover_every_requested_key(self):
        for keys, clients in [(20003, 8), (8, 8), (16, 8), (1, 1)]:
            parts = harness.partition_keys(keys, clients)
            self.assertEqual([i for part in parts for i in part], list(range(keys)))
            self.assertEqual(len(parts), clients)
            self.assertLessEqual(max(map(len, parts)) - min(map(len, parts)), 1)

    def test_evaluate_failures_auto_mode_and_legacy_mode(self):
        legacy_report = {
            "keys": 123, "clients": 16,
            "verify": {"calls": 123, "mismatches": 0, "errors": {}, "unknown_keys": 0},
            "reclaim": {"result": {"new_bytes": 100}, "cgroup_after": self.worker(10)},
            "cgroup_before_stop": self.worker(10),
            "cgroup_after_verify": self.worker(20),
            "restart": {"stop_exit_status": 0, "pid_before_stop": 10, "pid_after_wake": 20, "wake_status": {"storage": "open"}},
        }
        self.assertEqual(harness.evaluate_failures(legacy_report, {"unknown": 0}, auto_mode=False), [])

        trials = [{"max_keys_per_request": n, "verified_keys": 123, "worker_pid": 20,
                   "calls": 123 if n == 1 else 16, "errors": {}} for n in (1, 16, 16, 1)]
        paired = dict(legacy_report, compare_reads=16, read_trials=trials)
        self.assertEqual(harness.evaluate_failures(paired, {"unknown": 0}), [])
        for change in ({"calls": 15}, {"verified_keys": 122}, {"worker_pid": 10},
                       {"errors": {"busy": 1}}, {"max_keys_per_request": 1}):
            bad = dict(paired, read_trials=[trials[0], dict(trials[1], **change), *trials[2:]])
            self.assertIn("read_comparison_failed", harness.evaluate_failures(bad, {"unknown": 0}))

        scoped = {name: {"ok": True} for name in (
            "doc_reader_get", "doc_reader_same_named_sql", "doc_reader_kv_get",
            "sql_reader_query", "sql_reader_same_named_doc", "sql_reader_kv_get",
            "kv_writer_get", "kv_writer_same_named_doc", "kv_writer_same_named_sql")}
        refused = {name: {"ok": True} for name in (
            "create_index", "drop_table", "dml_through_sql_read", "schema_out_of_range",
            "duplicate_insert", "duplicate_primary_key")}
        auto_report = {
            "idle_denials": self.idle_proof(),
            "keys": 123, "clients": 16,
            "verify": {"calls": 123, "mismatches": 0, "errors": {}, "unknown_keys": 0},
            "reclaim": {"result": {"new_bytes": 100}, "cgroup_after": self.worker(10)},
            "cgroup_before_idle": self.worker(10),
            "cgroup_after_verify": self.worker(20),
            "auto_idle": {
                "pid_before_idle": 10,
                "timed_out": False,
                "stop_exit_status": 0,
                "cgroup_gone": True,
                "pid_gone": True,
                "matching_pids": [],
            },
            "auto_wake": {
                "pid_after_wake": 20,
                "ok": 15,
                "busy": 1,
                "errors": {},
                "exactly_one_new_worker": True,
            },
            "same_name": {
                "outcomes": {"acknowledged": 10, "refused": 0, "unknown": 0},
                "errors": {},
                "setup": {"refusals": refused},
                "scoped_before_reclaim": scoped.copy(),
                "scoped_after_wake": scoped.copy(),
                "verify_before_reclaim": {"checked": 48, "mismatches": 0, "errors": {}},
                "verify_after_reclaim": {"checked": 48, "mismatches": 0, "errors": {}},
                "verify_after_wake": {"checked": 48, "mismatches": 0, "errors": {}},
            },
            "sql_store_file_created": False,
        }
        # Graceful busy during concurrent wake is allowed when ok >= 1 and errors == {}.
        self.assertEqual(harness.evaluate_failures(auto_report, {"unknown": 0}, auto_mode=True), [])

        auto_report["cgroup_after_verify"] = self.worker(10)
        self.assertEqual(harness.evaluate_failures(auto_report, {"unknown": 0}, auto_mode=True),
                         ["cgroup_after_verify:cgroup_pid"])
        auto_report["cgroup_after_verify"] = self.worker(20)
        auto_report["verify"]["calls"] -= 1
        auto_report["auto_wake"]["ok"] -= 1
        del auto_report["same_name"]["scoped_after_wake"]["sql_reader_query"]
        del auto_report["same_name"]["setup"]["refusals"]["drop_table"]
        del auto_report["same_name"]["verify_after_reclaim"]
        auto_report["auto_idle"]["cgroup_gone"] = False
        auto_report["auto_wake"]["exactly_one_new_worker"] = False
        auto_report["sql_store_file_created"] = True
        failures = harness.evaluate_failures(auto_report, {"unknown": 0}, auto_mode=True)
        self.assertIn("verify_incomplete", failures)
        self.assertIn("auto_wake_incomplete", failures)
        self.assertIn("same_name_scoped_after_wake_incomplete", failures)
        self.assertIn("same_name_incomplete_refusals", failures)
        self.assertIn("same_name_verify_after_reclaim_failed", failures)
        self.assertIn("idle_cgroup_not_gone", failures)
        self.assertIn("auto_wake_worker_count", failures)
        self.assertIn("separate_sql_store_created", failures)


if __name__ == "__main__":
    unittest.main()

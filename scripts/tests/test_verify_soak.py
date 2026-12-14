"""Offline tests for the paired endurance soak report verifier."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.benchmarks.kv_competitors.verify_soak import (
    check_timeline,
    load_report,
    main,
    verify_files,
    verify_pair,
)

SCRIPT = ROOT / "scripts/benchmarks/kv_competitors/verify_soak.py"
SHIPPED_DIR = ROOT / "benchmarks/results/2026-12-12-08-shipped/endurance"
SHIPPED_ORDINARY = SHIPPED_DIR / "ordinary.json"
SHIPPED_ECONOMY = SHIPPED_DIR / "economy.json"
SHIPPED_SHA256 = "2744a18d65e1249b1cacb2fb77763ab270044b88da759f35ba9144579e87472d"


class VerifySoakTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ordinary_base = load_report(SHIPPED_ORDINARY)
        cls.economy_base = load_report(SHIPPED_ECONOMY)

    def pair(self):
        return copy.deepcopy(self.ordinary_base), copy.deepcopy(self.economy_base)

    def assert_rejected(self, ordinary, economy, digest=SHIPPED_SHA256, pattern=None):
        if pattern is None:
            with self.assertRaises(ValueError):
                verify_pair(ordinary, economy, digest)
        else:
            with self.assertRaisesRegex(ValueError, pattern):
                verify_pair(ordinary, economy, digest)

    def test_atomic_evidence_requires_all_cycles_both_profiles_and_restart(self):
        ordinary, economy = self.pair()
        pairs = []
        for cycle in range(1, ordinary["cycles"] + 1):
            data = b"".join(hashlib.shake_256(f"{cycle}/probe/{i:02}".encode()).digest(1024)
                            for i in range(64))
            pairs.append([hashlib.sha256(data).hexdigest()] * 2)
        for report in (ordinary, economy):
            report["atomic_probe"] = True
            report["load"]["result"]["atomic_cycles"] = copy.deepcopy(pairs)
            for phase in ("load", "restart"):
                report[phase]["result"]["atomic_final"] = pairs[-1][0]
        result = verify_pair(ordinary, economy, SHIPPED_SHA256)
        self.assertEqual(result["ordinary"]["atomic_probe"]["verified_reads"], 242)
        self.assert_rejected(ordinary, self.economy_base)
        for fault in ("missing", "stale", "partial", "restart", "undeclared"):
            bad = copy.deepcopy(economy)
            samples = bad["load"]["result"]["atomic_cycles"]
            if fault == "missing":
                samples.pop()
            elif fault == "stale":
                samples[1] = samples[0]
            elif fault == "partial":
                samples[0][1] = "0" * 64
            elif fault == "restart":
                bad["restart"]["result"]["atomic_final"] = pairs[-2][0]
            else:
                del bad["atomic_probe"]
            with self.subTest(fault=fault):
                self.assert_rejected(ordinary, bad, pattern="atomic")

    def test_required_atomic_cli_refuses_legacy_pair(self):
        with redirect_stderr(StringIO()) as errors:
            self.assertEqual(main([str(SHIPPED_ORDINARY), str(SHIPPED_ECONOMY),
                                   "--binary-sha256", SHIPPED_SHA256, "--require-atomic-probe"]), 1)
        self.assertIn("missing required atomic probes", errors.getvalue())

    def test_memory_history_must_cover_the_load_and_reclaims_must_fit(self):
        ordinary, economy = self.pair()
        del economy["load"]["history"][0]
        verify_pair(ordinary, economy, SHIPPED_SHA256)
        for window in (slice(1, None), slice(-10, None)):
            ordinary, economy = self.pair()
            del economy["load"]["history"][window]
            self.assert_rejected(ordinary, economy, pattern="history ends too early")
        for window in (slice(0, 5), slice(100, 105)):
            ordinary, economy = self.pair()
            del ordinary["load"]["history"][window]
            self.assert_rejected(ordinary, economy, pattern="gap in load history")
        ordinary, economy = self.pair()
        economy["load"]["result"]["reclaims"][0]["seconds"] = 60
        self.assert_rejected(ordinary, economy, pattern="excludes scheduled time")

    def test_missing_positions_reconcile_with_each_kind_and_lane(self):
        ordinary, economy = self.pair()
        for phase in ("load", "restart"):
            missing = economy[phase]["result"]["missing"]
            missing["sql"] += 1
            missing["kv"] -= 1
        self.assert_rejected(ordinary, economy, pattern="net deletes disagree")
        ordinary, economy = self.pair()
        workers = ordinary["load"]["result"]["workers"]
        for lane, delta in (("document_0", 5000), ("document_1", -5000)):
            workers[lane]["delete"]["count"] += delta
        self.assert_rejected(ordinary, economy, pattern="impossible net deletes")

    def test_load_cost_and_completion_denominators(self):
        ordinary, economy = self.pair()
        result = verify_pair(ordinary, economy, SHIPPED_SHA256)["economy"]
        stats = result["by_kind"]
        self.assertEqual(sum(v["completed"] for v in stats.values()), 1699423 + 2553255)
        self.assertEqual(sum(v["busy"] for v in stats.values()), 11812)
        self.assertEqual(stats["kv"]["busy_percent"], 0.35634)
        self.assertEqual(stats["sql"]["worst_success_bucket_p99_us"], 20269)
        cost = result["load_cost"]
        self.assertEqual(cost["cpu_usec_per_completion"], 201.68)
        self.assertEqual(cost["io_by_device"]["254:0"]["written_bytes_per_acknowledged_write"], 4306.6)
        for raw in ("", "8:0 rbytes=10 wbytes=20\n8:1 wbytes=20 rbytes=10"):
            ordinary["load"]["cgroup"]["io.stat"] = raw
            devices = verify_pair(ordinary, economy, SHIPPED_SHA256)["ordinary"]["load_cost"]["io_by_device"]
            self.assertEqual(set(devices), {"8:0", "8:1"} if raw else set())
        for raw in ("8:1 rbytes=1", "8:1 rbytes=1 wbytes=-1", "8:1 rbytes=1 wbytes=3 wbytes=4",
                    "8:0 rbytes=1 wbytes=2\n8:0 rbytes=3 wbytes=4"):
            ordinary["load"]["cgroup"]["io.stat"] = raw
            self.assert_rejected(ordinary, economy, pattern="io.stat")

    def test_admission_budget_matches_status_and_worker_refusals(self):
        ordinary, economy = self.pair()
        load = economy["load"]["result"]
        counters = {"full": 0, "expired": 1, "deadline": 0}
        info = load["economy_admission"] = dict(wait_ms=50, statement=counters.copy(),
                                               transaction=counters.copy(), sql_storage_busy=1)
        self.assertEqual(verify_pair(ordinary, economy, SHIPPED_SHA256)["economy"]["economy_admission"], info)
        for ms in (1, 250, 500):
            economy["admission_wait_ms"] = info["wait_ms"] = ms
            self.assertEqual(verify_pair(ordinary, economy, SHIPPED_SHA256)["economy"]["economy_admission"], info)
        for bad in (dict(unknown_outcomes=1), dict(wait_ms=50), dict(wait_ms=500.0), dict(sql_storage_busy=True),
                    dict(sql_storage_busy=100000), dict(statement=dict(counters, deadline=1)),
                    dict(transaction=dict(counters, expired=-1)), dict(transaction={"full": 0})):
            load["economy_admission"] = dict(info, **bad)
            self.assert_rejected(ordinary, economy)
        del load["economy_admission"]
        self.assert_rejected(ordinary, economy)

    def test_reclaim_wait_setting_is_bounded_explicit_and_economy_only(self):
        from scripts.benchmarks.kv_competitors.soak import parse_args

        ordinary, economy = self.pair()
        self.assertIsNone(parse_args(["server", "economy"]).reclaim_wait_ms)
        for ms in (0, 250, 500):
            args = parse_args(["server", "economy", "--reclaim-wait-ms", str(ms)])
            economy["reclaim_wait_ms"] = args.reclaim_wait_ms
            result = verify_pair(ordinary, economy, SHIPPED_SHA256)
            self.assertEqual(result["economy"]["reclaim_wait_ms"], ms)
        for value in (False, None, -1, 501, "250"):
            economy["reclaim_wait_ms"] = value
            self.assert_rejected(ordinary, economy, pattern="reclaim_wait_ms")
        del economy["reclaim_wait_ms"]
        ordinary["reclaim_wait_ms"] = 0
        self.assert_rejected(ordinary, economy, pattern="reclaim_wait_ms")
        for binary, profile, ms in (("server", "ordinary", "0"), ("client", "economy", "1"),
                                    ("server", "economy", "-1"), ("server", "economy", "501")):
            with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                parse_args([binary, profile, "--reclaim-wait-ms", ms])

    def test_verifies_prior_hour_shipped_reports_in_either_order_and_via_cli(self):
        forward = verify_files(SHIPPED_ORDINARY, SHIPPED_ECONOMY, SHIPPED_SHA256)
        reverse = verify_files(SHIPPED_ECONOMY, SHIPPED_ORDINARY, SHIPPED_SHA256)
        self.assertEqual(forward, reverse)

        self.assertEqual(forward["binary_sha256"], SHIPPED_SHA256)
        self.assertEqual((forward["keys"], forward["cycles"], forward["interval"]), (8192, 120, 30))

        ordinary = forward["ordinary"]
        self.assertEqual(ordinary["elapsed_seconds"], 3606.95)
        self.assertEqual(ordinary["memory_mib"], 512)
        self.assertEqual(ordinary["verified"], 24576)
        self.assertEqual((ordinary["reads"], ordinary["writes"], ordinary["busy"]), (4043734, 6067095, 0))
        self.assertEqual((ordinary["reclaims"], ordinary["oom_events"]), (0, 0))
        self.assertEqual(ordinary["memory"]["load_peak_mib"], 473.93)
        self.assertEqual(ordinary["memory"]["max_anon_mib"], 18.77)
        self.assertEqual(ordinary["memory"]["max_file_mib"], 439.49)

        economy = forward["economy"]
        self.assertEqual(economy["elapsed_seconds"], 3623.81)
        self.assertEqual(economy["memory_mib"], 64)
        self.assertEqual(economy["verified"], 24576)
        self.assertEqual((economy["reads"], economy["writes"], economy["busy"]), (1699423, 2553255, 11812))
        self.assertEqual((economy["reclaims"], economy["oom_events"]), (120, 0))
        self.assertEqual((economy["reclaim_median_ms"], economy["reclaim_max_ms"]), (169.55, 301.53))
        self.assertEqual(economy["memory"]["load_peak_mib"], 13.18)
        self.assertEqual(economy["memory"]["max_anon_mib"], 5.7)
        self.assertEqual(economy["memory"]["max_file_mib"], 3.79)

        proc = subprocess.run(
            [sys.executable, str(SCRIPT), str(SHIPPED_ECONOMY), str(SHIPPED_ORDINARY),
             "--binary-sha256", SHIPPED_SHA256],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), forward)

    def test_profile_pairing_arenas_and_runtime_metadata(self):
        ordinary, economy = self.pair()
        self.assert_rejected(ordinary, copy.deepcopy(ordinary), pattern="duplicate profile")
        self.assert_rejected(copy.deepcopy(economy), economy, pattern="duplicate profile")

        bad_profile, economy = self.pair()
        del bad_profile["profile"]
        self.assert_rejected(bad_profile, economy, pattern="profile")

        for mutate in (
            lambda o, e: e.update(arenas=1),
            lambda o, e: e.update(arenas=None),
            lambda o, e: e.update(arenas=True),
            lambda o, e: e.pop("arenas"),
            lambda o, e: o.update(arenas=3),
            lambda o, e: o.update(arenas=False),
            lambda o, e: o.pop("arenas"),
        ):
            ordinary, economy = self.pair()
            mutate(ordinary, economy)
            self.assert_rejected(ordinary, economy, pattern="arenas")

        # Matching optional runtime metadata passes; partial or mismatched fails.
        runtime = {
            "server_runtime": "python",
            "server_runtime_image": "python@sha256:" + "a" * 64,
            "server_version": "emda-server 0.8.0",
        }
        ordinary, economy = self.pair()
        ordinary.update(runtime)
        self.assert_rejected(ordinary, economy, pattern="runtimes do not match")
        economy.update(runtime)
        self.assertEqual(verify_pair(ordinary, economy, SHIPPED_SHA256)["keys"], 8192)

        for mutate in (
            lambda o, e: e.update(server_version="emda-server 0.8.1"),
            lambda o, e: e.pop("server_version"),
            lambda o, e: e.update(server_runtime="debian"),
            lambda o, e: e.update(server_runtime_image="python@sha256:short"),
        ):
            o2, e2 = copy.deepcopy(ordinary), copy.deepcopy(economy)
            mutate(o2, e2)
            self.assert_rejected(o2, e2)

    def test_digest_memory_limits_duration_and_alignment(self):
        ordinary, economy = self.pair()
        self.assert_rejected(ordinary, economy, digest="0" * 64, pattern="binary digest")
        self.assert_rejected(ordinary, economy, digest=SHIPPED_SHA256.upper(), pattern="lowercase hex")
        self.assert_rejected(ordinary, economy, digest="not-a-digest", pattern="lowercase hex")

        mutations = [
            ("ordinary_missing_binary", lambda o, e: o.pop("binary")),
            ("economy_wrong_binary", lambda o, e: e.update(binary="f" * 64)),
            ("ordinary_wrong_mem", lambda o, e: o.update(memory_mib=64)),
            ("economy_wrong_mem", lambda o, e: e.update(memory_mib=512)),
            ("ordinary_bool_mem", lambda o, e: o.update(memory_mib=True)),
            ("economy_missing_mem", lambda o, e: e.pop("memory_mib")),
            ("peak_exceeds_limit", lambda o, e: e["load"]["cgroup"].update({"memory.peak": str(65 * (1 << 20))})),
            ("ordinary_short_elapsed", lambda o, e: o["load"]["result"].update(elapsed_seconds=3599.9)),
            ("economy_nan_elapsed", lambda o, e: e["load"]["result"].update(elapsed_seconds=float("nan"))),
            ("economy_inf_elapsed", lambda o, e: e["load"]["result"].update(elapsed_seconds=float("inf"))),
            ("economy_bool_elapsed", lambda o, e: e["load"]["result"].update(elapsed_seconds=True)),
            ("economy_missing_elapsed", lambda o, e: e["load"]["result"].pop("elapsed_seconds")),
            ("short_schedule", lambda o, e: (o.update(interval=29), e.update(interval=29))),
            ("keys_mismatch", lambda o, e: e.update(keys=4096)),
            ("cycles_mismatch", lambda o, e: o.update(cycles=121)),
            ("interval_mismatch", lambda o, e: o.update(interval=31)),
            ("missing_keys", lambda o, e: o.pop("keys")),
            ("bool_cycles", lambda o, e: o.update(cycles=True)),
        ]
        for name, mutate in mutations:
            with self.subTest(case=name):
                ordinary, economy = self.pair()
                mutate(ordinary, economy)
                self.assert_rejected(ordinary, economy)

    def test_load_and_restart_verification_fields(self):
        mutations = [
            ("empty_restart_result", lambda o, e: o["restart"].update(result={})),
            ("missing_restart_digest", lambda o, e: e["restart"]["result"].pop("model_sha256")),
            ("missing_restart_verified", lambda o, e: o["restart"]["result"].pop("verified")),
            ("missing_restart_missing", lambda o, e: e["restart"]["result"].pop("missing")),
            ("missing_load_digest", lambda o, e: o["load"]["result"].pop("model_sha256")),
            ("mismatch_digest", lambda o, e: o["restart"]["result"].update(model_sha256="a" * 64)),
            ("mismatch_missing", lambda o, e: e["restart"]["result"]["missing"].update(kv=0)),
            ("wrong_verified_count", lambda o, e: (
                o["load"]["result"].update(verified=24575),
                o["restart"]["result"].update(verified=24575),
            )),
            ("missing_kind_omitted", lambda o, e: (
                o["load"]["result"]["missing"].pop("sql"),
                o["restart"]["result"]["missing"].pop("sql"),
            )),
            ("missing_kind_extra", lambda o, e: (
                o["load"]["result"]["missing"].update(extra=0),
                o["restart"]["result"]["missing"].update(extra=0),
            )),
            ("missing_count_bool", lambda o, e: (
                o["load"]["result"]["missing"].update(kv=False),
                o["restart"]["result"]["missing"].update(kv=False),
            )),
            ("missing_count_oob", lambda o, e: (
                o["load"]["result"]["missing"].update(kv=8193),
                o["restart"]["result"]["missing"].update(kv=8193),
            )),
            ("extra_restart_field", lambda o, e: o["restart"]["result"].update(extra=1)),
            ("missing_restart_phase", lambda o, e: o.pop("restart")),
            ("missing_load_phase", lambda o, e: e.pop("load")),
        ]
        for name, mutate in mutations:
            with self.subTest(case=name):
                ordinary, economy = self.pair()
                mutate(ordinary, economy)
                self.assert_rejected(ordinary, economy)

    def test_maxima_overlap_uses_half_open_monotonic_windows(self):
        load = dict(elapsed_seconds=1, reclaims=[dict(seconds=0.001)],
                    workers={"kv_0": {op: dict(max_us=1000) for op in ("read", "busy", "insert")}},
                    timeline_ns=dict(reclaims=[[1_000_000, 1_000_000]], maxima={"kv_0": {
                        "read": [0, 1_000_000], "busy": [1_000_000, 1_000_000],
                        "insert": [2_000_000, 1_000_999]}}))
        self.assertEqual(check_timeline(load), {"kv_0": ["busy"]})
        for bad in ([1_999_999, 1_000_000], [2_000_000, 1_001_000], [999_999_999, 1_000_000],
                    [False, 1_000_000], [], None):
            with self.subTest(span=bad), self.assertRaises(ValueError):
                copy_load = copy.deepcopy(load)
                copy_load["timeline_ns"]["maxima"]["kv_0"]["insert"] = bad
                check_timeline(copy_load)
        for bad in ([], [[1_000_000, 999_999]], [[-1, 1_000_000]]):
            with self.subTest(reclaims=bad), self.assertRaises(ValueError):
                copy_load = copy.deepcopy(load)
                copy_load["timeline_ns"]["reclaims"] = bad
                check_timeline(copy_load)

    def test_paired_reports_require_matching_timing_coverage(self):
        ordinary, economy = self.pair()
        for report in (ordinary, economy):
            load = report["load"]["result"]
            maxima = {}
            for name, ops in load["workers"].items():
                t = 0
                maxima[name] = {}
                for op, bucket in ops.items():
                    duration = bucket["max_us"] * 1000
                    maxima[name][op] = [t, duration]
                    t += duration
            windows = []
            for i, phase in enumerate(load["reclaims"]):
                ns = round(phase["seconds"] * 1e9)
                phase["seconds"] = ns / 1e9
                windows.append([(i+1) * 30_000_000_000, ns])
            load["timeline_ns"] = dict(maxima=maxima, reclaims=windows)
        result = verify_pair(ordinary, economy, SHIPPED_SHA256)
        self.assertEqual(result["ordinary"]["maxima_overlapping_reclaim"], {})
        del ordinary["load"]["result"]["timeline_ns"]
        self.assert_rejected(ordinary, economy, pattern="timing modes")
        del economy["load"]["result"]["timeline_ns"]["maxima"]["sql_0"]
        self.assert_rejected(ordinary, economy, pattern="missing worker timings")

    def test_workload_must_fit_driver_limits(self):
        for field, value, pattern in (("keys", 16385, "16384 keys"), ("cycles", 121, "120 cycles"),
                                      ("interval", 61, "60 seconds")):
            with self.subTest(field=field):
                ordinary, economy = self.pair()
                ordinary[field] = economy[field] = value
                self.assert_rejected(ordinary, economy, pattern=pattern)

    def test_unrecognized_outcomes_cannot_pass_as_success(self):
        for path in ((), ("load",), ("restart",), ("load", "result"), ("restart", "result")):
            with self.subTest(path=path):
                ordinary, economy = self.pair()
                obj = ordinary
                for key in path:
                    obj = obj[key]
                obj["unknown_outcomes"] = 1
                self.assert_rejected(ordinary, economy)

    def test_six_lanes_complete_crud(self):
        mutations = [
            ("missing_lane", lambda o, e: o["load"]["result"]["workers"].pop("sql_1")),
            ("extra_lane", lambda o, e: o["load"]["result"]["workers"].update(
                kv_2=copy.deepcopy(o["load"]["result"]["workers"]["kv_0"]))),
            ("missing_delete", lambda o, e: e["load"]["result"]["workers"]["document_0"].pop("delete")),
            ("missing_insert", lambda o, e: o["load"]["result"]["workers"]["kv_0"].pop("insert")),
            ("missing_update", lambda o, e: o["load"]["result"]["workers"]["sql_0"].pop("update")),
            ("missing_read", lambda o, e: e["load"]["result"]["workers"]["kv_1"].pop("read")),
            ("unknown_action", lambda o, e: o["load"]["result"]["workers"]["kv_0"].update(
                error={"count": 1, "p50_us": 1, "p99_us": 1, "max_us": 1})),
            ("zero_count", lambda o, e: o["load"]["result"]["workers"]["kv_0"]["read"].update(count=0)),
            ("bool_count", lambda o, e: o["load"]["result"]["workers"]["kv_0"]["read"].update(count=True)),
            ("inverted_percentiles", lambda o, e: e["load"]["result"]["workers"]["sql_1"]["update"].update(
                p50_us=999999)),
            ("missing_bucket_key", lambda o, e: o["load"]["result"]["workers"]["kv_0"]["read"].pop("p99_us")),
            ("missing_workers", lambda o, e: o["load"]["result"].pop("workers")),
        ]
        for name, mutate in mutations:
            with self.subTest(case=name):
                ordinary, economy = self.pair()
                mutate(ordinary, economy)
                self.assert_rejected(ordinary, economy)

    def test_oom_cgroup_history_and_economy_reclaims(self):
        mutations = [
            ("load_oom", lambda o, e: e["load"]["cgroup"].update(
                {"memory.events": "low 0\nhigh 0\nmax 0\noom 1\noom_kill 0\noom_group_kill 0"})),
            ("restart_oom_kill", lambda o, e: o["restart"]["cgroup"].update(
                {"memory.events": "low 0\nhigh 0\nmax 0\noom 0\noom_kill 1\noom_group_kill 0"})),
            ("load_oom_group_kill", lambda o, e: e["load"]["cgroup"].update(
                {"memory.events": "low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\noom_group_kill 1"})),
            ("missing_oom_line", lambda o, e: o["load"]["cgroup"].update({"memory.events": "low 0\nhigh 0"})),
            ("missing_cgroup", lambda o, e: e["restart"].pop("cgroup")),
            ("empty_load_history", lambda o, e: o["load"].update(history=[])),
            ("non_increasing_history", lambda o, e: e["load"]["history"][1].update(
                seconds=e["load"]["history"][0]["seconds"])),
            ("decreasing_history_peak", lambda o, e: o["load"]["history"][-1].update(peak=1)),
            ("history_peak_exceeds_cgroup", lambda o, e: e["load"]["history"][-1].update(
                peak=int(e["load"]["cgroup"]["memory.peak"]) + 1)),
            ("missing_restart_history", lambda o, e: o["restart"].pop("history")),
            ("short_economy_reclaims", lambda o, e: e["load"]["result"]["reclaims"].pop()),
            ("extra_economy_reclaims", lambda o, e: e["load"]["result"]["reclaims"].append(
                copy.deepcopy(e["load"]["result"]["reclaims"][-1]))),
            ("ordinary_unexpected_reclaim", lambda o, e: o["load"]["result"]["reclaims"].append(
                copy.deepcopy(e["load"]["result"]["reclaims"][0]))),
            ("missing_reclaims", lambda o, e: e["load"]["result"].pop("reclaims")),
            ("reclaim_zero_seconds", lambda o, e: e["load"]["result"]["reclaims"][0].update(seconds=0)),
            ("reclaim_missing_field", lambda o, e: e["load"]["result"]["reclaims"][0]["result"].pop("folded_runs")),
            ("reclaim_bound_exceeded", lambda o, e: e["load"]["result"]["reclaims"][0]["result"].update(
                new_bytes=e["load"]["result"]["reclaims"][0]["result"]["new_bound_bytes"] + 1)),
            ("reclaim_zero_bytes", lambda o, e: e["load"]["result"]["reclaims"][0]["result"].update(new_bytes=0)),
        ]
        for name, mutate in mutations:
            with self.subTest(case=name):
                ordinary, economy = self.pair()
                mutate(ordinary, economy)
                self.assert_rejected(ordinary, economy)

    def test_malformed_json_duplicate_keys_and_cli_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("invalid_json", "{not json"),
                ("non_object", "[]"),
                ("duplicate_key", '{"profile": "ordinary", "profile": "economy"}'),
                ("nan_constant", '{"elapsed_seconds": NaN}'),
            ]
            for name, content in cases:
                with self.subTest(case=name):
                    bad = root / f"{name}.json"
                    bad.write_text(content, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_report(bad)

            stdout = StringIO()
            stderr = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = main([str(root / "missing.json"), str(SHIPPED_ECONOMY),
                             "--binary-sha256", SHIPPED_SHA256])
            self.assertEqual(code, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("error:", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

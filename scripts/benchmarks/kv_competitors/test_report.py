"""Guard against misleading results when lab data is incomplete or mixed."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.benchmarks.kv_competitors.report import (
    ENGINES, operation_rows, resources, summarize, validate_timings,
)
from scripts.benchmarks.kv_competitors.stats import aggregate_rounds, compute_wall_throughput


class ComparisonTest(unittest.TestCase):
    def test_operations_use_round_medians_and_true_maximum(self):
        rounds = []
        for mid, tail, worst in ((10, 30, 900), (20, 25, 50), (15, 40, 60)):
            sample = dict(count=100, p50_us=mid, p99_us=tail, max_us=worst)
            rounds.append(dict(latency_us=dict(get=sample, get_hit=sample, get_miss=None,
                                               insert=None, overwrite=None, delete=None)))
        self.assertEqual(list(operation_rows("profile", rounds)), [
            "| profile | get | 100 | 15.00 | 30.00 | 900.00 |",
            "| profile | get_hit | 100 | 15.00 | 30.00 | 900.00 |",
        ])

    def test_reject_inconsistent_breakdown(self):
        source = Path(__file__).resolve().parents[3] / "benchmarks/results/2026-12-12-kv-hot"
        for kind, field, parent in (("get_hit", "mean_us", "get"), ("insert", "max_us", "overall")):
            run = json.loads((source / "ordinary.json").read_text())["benchmark"]
            sample = run["rounds"][0]["latency_us"][kind]
            sample[field] += 1 if field == "mean_us" else 100000
            with self.assertRaisesRegex(ValueError, f"inconsistent {parent} breakdown"):
                validate_timings(run, "ordinary")

    def test_reference_and_rejections(self):
        source = Path(__file__).resolve().parents[3] / "benchmarks/results/2026-12-12-kv-hot"
        table = summarize(source)
        self.assertEqual(len(table.splitlines()), 2 + len(ENGINES))
        self.assertIn("| sqlite | 3758 |", table)
        details = summarize(source, operations=True)
        self.assertTrue(details.startswith(table + "\n\n"))
        self.assertIn("| ordinary | get_hit | 15176 | 365.92 | 1386.41 | 3472.60 |", details)
        with TemporaryDirectory() as tmp:
            target = Path(tmp)
            for name in ENGINES:
                filename = f"{name}.json"
                (target / filename).write_bytes((source / filename).read_bytes())
            sql = target / "sqlite.json"
            original = sql.read_text()
            for change in (
                lambda r: r.update(budget="equal-total", container_limits=[
                    "--cpus=4", "--memory=1024m", "--memory-swap=1024m"]),
                lambda r: r.update(budget="equal-total", container_limits=[]),
                lambda r: r["benchmark"]["engine_profile"]["durability"].update(mode="wal_normal"),
                lambda r: r["benchmark"]["workload"].update(seed=0),
                lambda r: r["benchmark"]["summary"].update(median_wall_ops_per_sec=9999999),
                lambda r: r["benchmark"]["rounds"][0].update(round_index=1),
                lambda r: r["benchmark"]["rounds"][0]["throughput"].update(wall_ns=1),
                lambda r: r["benchmark"]["rounds"][0]["latency_us"]["overall"].update(mean_us=-1),
                lambda r: r["benchmark"]["rounds"][0]["latency_us"]["get"].update(count=0),
                lambda r: r["benchmark"]["rounds"][0]["latency_us"]["overall"].update(p99_us=0),
                lambda r: r["benchmark"]["rounds"][0]["correctness"].update(mismatches=1),
                lambda r: r["benchmark"]["rounds"][0]["correctness"].update(reopen_storage_verified=False),
                lambda r: r["benchmark"]["engine_profile"]["durability"].update(durable_per_write=False),
                lambda r: r["client_after"].update({"memory.events": "oom 1\noom_kill 0"}),
                lambda r: r["client_after"].update({"cpu.stat": "usage_usec 0"}),
            ):
                data = json.loads(original)
                change(data)
                sql.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    summarize(target)

    def test_wide_wall_time_must_fit_recorded_requests_even_with_recomputed_rates(self):
        source = Path(__file__).resolve().parents[3] / "benchmarks/results/2026-12-12-kv-wide"
        for name, message in (("ordinary", "insufficient wall time"), ("sqlite", "longer than the round")):
            run = json.loads((source / f"{name}.json").read_text())["benchmark"]
            validate_timings(run, name)
            count = run["workload"]["timed_total_ops"]
            run["rounds"][0]["throughput"] = compute_wall_throughput(count, 1_000_000_000)
            run["summary"].update(aggregate_rounds(run["rounds"], {}))
            with self.assertRaisesRegex(ValueError, message):
                validate_timings(run, name)

    def test_reject_resource_resets_before_combining_devices(self):
        def sample(peak, traffic):
            return {"memory.peak": str(peak), "memory.events": "oom 0\noom_kill 0",
                    "cpu.stat": "usage_usec 10", "io.stat": traffic}

        record = {"before": sample(12, "8:0 rbytes=4 wbytes=5"),
                  "after": sample(20, "8:0 rbytes=5 wbytes=7\n8:1 rbytes=9 wbytes=10")}
        self.assertEqual(resources(record, "ordinary", ""), (0, 10, 12, 20))
        record["after"]["memory.peak"] = "11"
        with self.assertRaisesRegex(ValueError, "resource"):
            resources(record, "ordinary", "")
        for device in ("", "8:0 rbytes=3 wbytes=7\n", "8:0 rbytes=5 wbytes=1\n"):
            record["after"] = sample(20, device + "8:1 rbytes=9 wbytes=10")
            with self.assertRaisesRegex(ValueError, "8:0"):
                resources(record, "ordinary", "")

    def test_server_runtimes_must_match_or_both_be_legacy(self):
        source = Path(__file__).resolve().parents[3] / "benchmarks/results/2026-12-12-kv-hot"
        with TemporaryDirectory() as tmp:
            target = Path(tmp)
            for name in ENGINES:
                filename = f"{name}.json"
                (target / filename).write_bytes((source / filename).read_bytes())
            for name in ("ordinary", "economy"):
                path = target / f"{name}.json"
                row = json.loads(path.read_text())
                row.update(server_runtime="python", server_version="emda-server 0.8.0",
                           server_runtime_image="python@sha256:" + "a" * 64)
                path.write_text(json.dumps(row))
                if name == "ordinary":
                    with self.assertRaisesRegex(ValueError, "runtimes differ"):
                        summarize(target)
            self.assertEqual(summarize(target), summarize(source))
            row["server_runtime_image"] = "python@sha256:" + "b" * 64
            path.write_text(json.dumps(row))
            with self.assertRaisesRegex(ValueError, "runtimes differ"):
                summarize(target)
            del row["server_version"]
            path.write_text(json.dumps(row))
            with self.assertRaisesRegex(ValueError, "incomplete runtime"):
                summarize(target)

    def test_driver_cost_and_separate_peaks(self):
        source = Path(__file__).resolve().parents[3] / "benchmarks/results/2026-12-12-kv-hot"
        with TemporaryDirectory() as tmp:
            target = Path(tmp)
            for name in ENGINES:
                filename = f"{name}.json"
                (target / filename).write_bytes((source / filename).read_bytes())
            path = target / "ordinary.json"
            record = json.loads(path.read_text())
            for prefix, size in (("", 7), ("client_", 10)):
                record[prefix + "before"]["cpu.stat"] = "usage_usec 1"
                record[prefix + "after"]["cpu.stat"] = f"usage_usec {size * 1000000 + 1}"
                record[prefix + "before"]["memory.peak"] = str(2**20)
                record[prefix + "after"]["memory.peak"] = str(size * 2**20)
            path.write_text(json.dumps(record))
            table = summarize(target, include_driver=True)
            self.assertIn("| 17.00 | 10.00–17.00 |", table)
            self.assertIn("| 7.00 | 7.00 |", summarize(target))
            sqlite = next(row for row in table.splitlines() if row.startswith("| sqlite "))
            self.assertIn(sqlite, summarize(target).splitlines())
            record["client_after"]["memory.events"] = "oom 1\noom_kill 0"
            path.write_text(json.dumps(record))
            with self.assertRaises(ValueError):
                summarize(target, include_driver=True)

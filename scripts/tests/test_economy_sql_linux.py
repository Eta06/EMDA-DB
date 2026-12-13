"""Offline checks for the bounded SQL comparison and its failure paths."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.benchmarks import economy_sql_linux as bench


class LinuxSqlTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, value in (("cpu.max", "200000 100000"), ("memory.max", "67108864"),
                            ("memory.swap.max", "0"), ("cpu.stat", "usage_usec 1000")):
            (self.root / name).write_text(value)
        self.usage = {"memory.events": "oom 0\noom_kill 0\noom_group_kill 0",
                      "memory.peak": "8388608", "cpu.stat": "usage_usec 302000"}
        self.result = dict(cpu_samples_us=[1000, 101000, 101200, 201200, 201400, 301400],
                           cells={mode: dict(mode=mode, verified=5000, requests=5000, warmup=128,
                                             mismatches=0, server_cpu=dict(total_ms=100))
                                  for mode in bench.point.MODES})

    def test_limits_are_checked_independently(self):
        self.assertEqual(bench.read_limits(self.root)["memory.max"], "67108864")
        for name, value in (("cpu.max", "100000 100000"), ("memory.max", "67108865"),
                            ("memory.swap.max", "4096")):
            path = self.root / name
            previous = path.read_text()
            path.write_text(value)
            with self.assertRaises(RuntimeError):
                bench.read_limits(self.root)
            path.write_text(previous)

    def test_require_complete_match_and_plausible_cpu(self):
        self.assertEqual(bench.check_trial(self.result, 1000, self.usage)["peak_bytes"], 8388608)
        for field, value in (("verified", 4999), ("mismatches", 1), ("warmup", 0),
                             ("server_cpu", {"total_ms": 40})):
            cell = self.result["cells"]["rotating_three"]
            previous = cell[field]
            cell[field] = value
            with self.assertRaises(RuntimeError):
                bench.check_trial(self.result, 1000, self.usage)
            cell[field] = previous
        for before, after in ((1001, 302000), (1000, 300000)):
            with self.assertRaises(RuntimeError):
                bench.check_trial(self.result, before, {**self.usage, "cpu.stat": f"usage_usec {after}"})
        self.result["cpu_samples_us"][2] = 100000
        with self.assertRaises(RuntimeError):
            bench.check_trial(self.result, 1000, self.usage)

    def test_peak_and_oom(self):
        for name in ("oom", "oom_kill", "oom_group_kill"):
            events = self.usage["memory.events"].replace(name + " 0", name + " 1")
            with self.assertRaises(RuntimeError):
                bench.check_trial(self.result, 1000, {**self.usage, "memory.events": events})
        for peak in (0, 67108865):
            with self.assertRaises(RuntimeError):
                bench.check_trial(self.result, 1000, {**self.usage, "memory.peak": peak})

    def test_wrong_sql_type_is_a_mismatch(self):
        for wrong in (True, 1.0):
            with self.assertRaises(AssertionError):
                bench.point.verify_sql_read({"columns": ["id"], "rows": [[wrong]]},
                                            ["id"], [1], context="row")

    def test_server_removed_after_client_failure_or_unclean_exit(self):
        (self.root / "config").write_text('{"projects":[{}]}')
        for value in (RuntimeError("client failed"), json.dumps(self.result)):
            with patch.object(bench.lab, "setup_emda", return_value=([], "temporary")), \
                 patch.object(bench, "cgroup", return_value=self.root), \
                 patch.object(bench.lab, "sample", return_value=self.usage), \
                 patch.object(bench.lab, "docker") as docker:
                docker.side_effect = ["id", value, "id", "1 false", ""]
                with self.assertRaises(RuntimeError):
                    bench.trial(self.root / "binary", self.root)
                docker.assert_called_with("rm", "-fv", "id")
                self.assertNotIn("temporary", docker.call_args_list[1].args)


if __name__ == "__main__":
    unittest.main()

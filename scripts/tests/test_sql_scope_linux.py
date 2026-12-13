"""Negative controls for concurrent Linux SQL evidence."""
from copy import deepcopy
import unittest

from scripts.benchmarks import sql_scope_linux as bench


class ScopeLinuxTest(unittest.TestCase):
    def setUp(self):
        self.usage = {"memory.events": "oom 0\noom_kill 0", "memory.peak": "8388608",
                      "cpu.stat": "usage_usec 7000"}
        n = bench.REQUESTS
        self.result = {"profiles": {}}
        start = 1000000
        for profile in ("ordinary", "economy"):
            cells = self.result["profiles"][profile] = {}
            for name in ("two", "three", "mixed"):
                names = ["operator", "red", "blue", "denied"] if name == "mixed" else ["operator"] * 4
                lanes = []
                for role in names:
                    hidden = n//2 if role in ("red", "blue") else 0
                    forbidden = n if role == "denied" else 0
                    lanes.append(dict(credential=role, visible=n-hidden-forbidden, hidden=hidden,
                                      forbidden=forbidden, p50_us=20, p99_us=60, max_us=80))
                cells[name] = dict(lanes=lanes, seconds=1, reads_per_second=n*(3 if name == "mixed" else 4),
                                   cpu_interval_ns=[start, start+1000000], server_cpu_ns=1000000)
                start += 1000000

    def test_full_run(self):
        metrics = bench.validate(self.result, 1000, self.usage)
        self.assertEqual(metrics["peak_bytes"], 8388608)

    def test_reject_bad_cpu_or_denial_accounting(self):
        for change in (dict(cpu_interval_ns=[5999999, 6999999]),
                       dict(cpu_interval_ns=[6000001, 7000001]),
                       dict(server_cpu_ns=0), dict(seconds=float("nan")),
                       dict(reads_per_second=bench.REQUESTS*4)):
            data = deepcopy(self.result)
            data["profiles"]["economy"]["mixed"].update(change)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                bench.validate(data, 1000, self.usage)

    def test_reject_missing_wrong_or_reordered_lanes(self):
        for change in (dict(credential="blue"), dict(hidden=0), dict(p99_us=81),
                       dict(visible=bench.REQUESTS), dict(max_us=float("inf"))):
            data = deepcopy(self.result)
            data["profiles"]["ordinary"]["mixed"]["lanes"][1].update(change)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                bench.validate(data, 1000, self.usage)
        self.result["profiles"]["ordinary"]["mixed"]["lanes"].pop()
        with self.assertRaises(RuntimeError):
            bench.validate(self.result, 1000, self.usage)

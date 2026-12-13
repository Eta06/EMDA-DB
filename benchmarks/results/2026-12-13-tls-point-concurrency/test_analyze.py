"""Exercise validation against a real recorded run. Run here with python3 -m unittest."""
import gzip
import json
from pathlib import Path
import unittest

import analyze


class VerifyTrial(unittest.TestCase):
    def setUp(self):
        with gzip.open(Path(__file__).with_name("results.jsonl.gz"), "rt") as source:
            self.row = json.loads(next(source))
        self.hashes = [analyze.workload(i) for i in range(5)]

    def check(self):
        return analyze.check(self.row, 4, 64, 0, {"A": self.row["binary"]}, self.hashes)

    def test_overlap_required(self):
        self.assertGreater(self.check()["overlap_pct"], 0)
        # Serialize each PUT before the first GET without changing any duration.
        row = self.row
        t = 0
        for i, duration in enumerate(row["lanes"][0]):
            row["starts"][0][i] = t
            t += duration
            for lane in range(1, 5):
                for j in range(5*i, 5*i+5):
                    row["starts"][lane][j] = t
                    t += row["lanes"][lane][j]
        row["elapsed_ns"] = t
        with self.assertRaisesRegex(ValueError, "no overlapping"):
            self.check()

    def test_over_limit_is_rejected_by_default(self):
        self.row["load"]["memory.peak"] = self.row["load"]["memory.max"] + 1
        with self.assertRaisesRegex(ValueError, "peak exceeded limit"):
            self.check()

    def test_bad_records(self):
        cases = [
            (("arm",), "B"), (("workloads", 1), "wrong"), (("before", "records.log", "resident"), 1),
            (("load", "memory.max"), 1), (("restart", "oom"), 1), (("reopened",), 599),
            (("load", "economy", "grouped_records"), 599), (("lanes", 1, 0), -1),
            (("elapsed_ns",), 1), (("starts", 0), []), (("starts", 2, 1), 0),
        ]
        for path, bad in cases:
            with self.subTest(path=path):
                target = self.row
                for key in path[:-1]:
                    target = target[key]
                previous = target[path[-1]]
                target[path[-1]] = bad
                with self.assertRaises(ValueError):
                    self.check()
                target[path[-1]] = previous

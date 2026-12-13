"""Negative controls using the first complete four-arm series."""
import gzip
import json
from pathlib import Path
import unittest

from summarize import trace


class PolicyTest(unittest.TestCase):
    def setUp(self):
        with gzip.open(Path(__file__).with_name("results.jsonl.gz"), "rt") as stream:
            self.row = next(json.loads(line) for line in stream if '"arm":"C"' in line)
        trace(self.row, "load")
        trace(self.row, "restart")

    def test_wrong_threshold(self):
        self.row["restart"]["limits"]["high"] = "max"
        with self.assertRaisesRegex(ValueError, "resource policy"):
            trace(self.row, "restart")

    def test_wrong_period_same_ratio(self):
        self.row["load"]["limits"].update(period=10000, quota=10000)
        with self.assertRaisesRegex(ValueError, "resource policy"):
            trace(self.row, "load")

    def test_truncated_trace(self):
        self.row["load"]["samples"] = self.row["load"]["samples"][:2]
        with self.assertRaisesRegex(ValueError, "partial trace"):
            trace(self.row, "load")

    def test_counter_reset(self):
        self.row["load"]["samples"][-1][-1] = 0
        with self.assertRaisesRegex(ValueError, "counter or time regression"):
            trace(self.row, "load")


if __name__ == "__main__":
    unittest.main()

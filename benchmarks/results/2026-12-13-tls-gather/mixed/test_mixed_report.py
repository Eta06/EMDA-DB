"""Offline checks against one archived Linux trial."""
import json
from pathlib import Path
import unittest

from verify_mixed import verify


class MixedReport(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).with_name("mixed-steady.jsonl")
        self.row = json.loads(path.read_text().splitlines()[0])

    def test_restart_and_load(self):
        verify(self.row, "steady", 0, 4000)
        for key in ("writes", "reads_verified", "final_live", "final_absent", "syncs"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify(dict(self.row, **{key: self.row[key] - 1}), "steady", 0, 4000)

    def test_reject_wrong_arm_and_resources(self):
        with self.assertRaises(ValueError):
            verify(self.row, "steady", 1, 4000)
        for change in (dict(memory_peak=513 << 20), dict(cpu_us_per_op=0),
                       dict(memory_events=dict(oom=1, oom_kill=0))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify(dict(self.row, resources={**self.row["resources"], **change}), "steady", 0, 4000)

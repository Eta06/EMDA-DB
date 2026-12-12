"""Argument and duration limits for the Docker maintenance exercise."""
from contextlib import redirect_stderr
from io import StringIO
import unittest

from scripts.benchmarks.kv_competitors.maintenance import parse_args


class MaintenanceArgsTest(unittest.TestCase):
    def test_previous_defaults_and_longer_run(self):
        default = parse_args(["server"])
        self.assertEqual((default.keys, default.cycles, default.interval), (24, 5, 10))
        longer = parse_args(["server", "--keys", "512", "--cycles", "12", "--interval", "10"])
        self.assertEqual((longer.keys, longer.cycles, longer.interval), (512, 12, 10))

    def test_no_starved_writer_or_unbounded_trial(self):
        for flags in [["--keys", "1"], ["--keys", "4097"], ["--cycles", "0"],
                      ["--interval", "-1"], ["--cycles", "11", "--interval", "60"]]:
            with self.subTest(flags=flags), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                parse_args(["server", *flags])
            self.assertEqual(error.exception.code, 2)

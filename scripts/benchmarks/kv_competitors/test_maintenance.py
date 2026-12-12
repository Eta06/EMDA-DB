"""Argument and duration limits for the Docker maintenance exercise."""
from contextlib import redirect_stderr
from io import StringIO
import unittest

from scripts.benchmarks.kv_competitors import fleet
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


class FleetArgsTest(unittest.TestCase):
    def test_shutdown_evidence(self):
        self.assertTrue(fleet.parse_args(["server", "--open-shutdown"]).open_shutdown)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            fleet.parse_args(["server", "--pressure", "--open-shutdown"])
        line = 'ECONOMY_STATS {"worker_errors":0}\n'
        self.assertEqual(fleet.joined_workers("ready\n" + line * 2, 2), 2)
        for bad in ("", line * 2, line.replace("0", "1"), "ECONOMY_STATS {"):
            with self.assertRaises((RuntimeError, ValueError)):
                fleet.joined_workers(bad, 1)

    def test_profiles_and_queue_bounds(self):
        args = fleet.parse_args(["server"])
        self.assertEqual((args.projects, args.pages, args.queued_wakes), (24, 0, 4))
        args = fleet.parse_args(["server", "--pressure", "--projects", "128",
                                 "--pages", "4", "--queued-wakes", "128"])
        self.assertEqual((args.projects, args.pages, args.queued_wakes), (128, 4, 128))
        self.assertTrue(args.pressure)
        for flag, bad in [("--pages", [-1, 17]), ("--projects", [23, 129]),
                          ("--queued-wakes", [-1, 129])]:
            for value in bad:
                with self.subTest(flag=flag, value=value), redirect_stderr(StringIO()):
                    with self.assertRaises(SystemExit) as error:
                        fleet.parse_args(["server", flag, str(value)])
                    self.assertEqual(error.exception.code, 2)

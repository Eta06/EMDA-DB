"""Fail release checks on missing modules, empty suites, skips or partial execution."""
import os
from pathlib import Path
import unittest


def run_required(label, modules):
    if not Path(os.environ.get("EMDA_SERVER", "")).is_file():
        raise SystemExit("EMDA_SERVER must point to the extracted server")
    suites = [unittest.defaultTestLoader.loadTestsFromName(name) for name in modules]
    if not suites or any(not suite.countTestCases() for suite in suites):
        raise SystemExit(f"Missing mandatory {label} tests")
    suite = unittest.TestSuite(suites)
    expected = suite.countTestCases()
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return int(not result.wasSuccessful() or bool(result.skipped) or result.testsRun != expected)

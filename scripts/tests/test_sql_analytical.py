"""Regression checks for the analytical benchmark recorder."""

import subprocess
import sys
import unittest

from scripts.benchmarks.sql_analytical import _validate_trial


class AnalyticalRecorderTests(unittest.TestCase):
    def test_measured_command_drains_verbose_stderr(self):
        script = """
import sys
from scripts.benchmarks.sql_analytical import _run_measured

worker = "import sys; sys.stderr.write('e' * 131072); print('done')"
stdout, usage = _run_measured([sys.executable, "-c", worker])
assert stdout.strip() == "done"
assert usage["peak_rss_bytes"] > 0
"""
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=15
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_trial_rejects_missing_results_and_invalid_cache_evidence(self):
        plan = {"rows": 1, "samples": 1, "queries": [("scan", "SELECT 1", [[1]])]}
        result = {"case": "scan", "result_rows": 1, "samples_us": [1.0]}
        records = [{"backend": "sqlite", "rows": 1, "results": [result]}]
        with self.assertRaisesRegex(ValueError, "unexpected benchmark backends"):
            _validate_trial([], "sqlite", plan, False)

        result["cold_log_samples"] = [
            {"storage_read_bytes": 0, "warm_storage_read_bytes": 0}
        ]
        with self.assertRaisesRegex(ValueError, "invalid cold/warm cache evidence"):
            _validate_trial(records, "sqlite", plan, True)
        result["cold_log_samples"][0]["storage_read_bytes"] = 4096
        _validate_trial(records, "sqlite", plan, True)

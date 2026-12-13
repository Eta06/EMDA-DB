"""Require all certificate rotation and revocation tests on the packaged server."""
import os
from pathlib import Path
import unittest

MODULES = (
    "scripts.tests.test_crl_rollout",
    "scripts.tests.test_publish_crl",
    "scripts.tests.test_tls_chain_rotation",
    "scripts.tests.test_tls_management_rotation",
)


def main():
    if not Path(os.environ.get("EMDA_SERVER", "")).is_file():
        raise SystemExit("EMDA_SERVER must point to the extracted server")
    suites = [unittest.defaultTestLoader.loadTestsFromName(name) for name in MODULES]
    if any(not suite.countTestCases() for suite in suites):
        raise SystemExit("Missing mandatory TLS tests")
    suite = unittest.TestSuite(suites)
    expected = suite.countTestCases()
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return int(not result.wasSuccessful() or bool(result.skipped) or result.testsRun != expected)


if __name__ == "__main__":
    raise SystemExit(main())

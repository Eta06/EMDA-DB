"""Run mandatory TLS drills on the release artifact and reject skips."""
import os
from pathlib import Path
import sys
import unittest


def main() -> int:
    old, new = (Path(os.environ[name]).resolve(strict=True)
                for name in ("EMDA_RELEASED_SERVER", "EMDA_SERVER"))
    if old.samefile(new):
        raise ValueError("upgrade drill requires separate server binaries")
    sys.path.insert(0, str(Path(__file__).resolve().parent / "tests"))
    names = [
        "test_crash_upgrade_drill.CrashUpgradeTest.test_real_upgrade",
        "test_durability_observer.ObserverTest.test_tls_restart",
        "test_durability_observer.ObserverTest.test_tls_atomic_restart",
        "test_wide_kv_recovery.WideRecoveryTest.test_tls_wide_restart",
        "test_wide_kv_recovery.WideRecoveryTest.test_tls_point_restart",
    ]
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return int(not result.wasSuccessful() or bool(result.skipped) or result.testsRun != len(names))


if __name__ == "__main__":
    sys.exit(main())

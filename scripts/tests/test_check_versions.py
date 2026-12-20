"""Exercise the offline version check on release and prerelease metadata."""

from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "check_versions.py"


class VersionChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for directory in ("fuzz", "sdk/python", "sdk/node", "apps/lens"):
            (self.root / directory).mkdir(parents=True)

    def populate(self, version="0.9.0"):
        (self.root / "Cargo.toml").write_text(f'[package]\nname = "database-engine"\nversion = "{version}"\n')
        for name in ("Cargo.lock", "fuzz/Cargo.lock"):
            (self.root / name).write_text(
                'version = 4\n[[package]]\nname = "other"\nversion = "1.2.3"\n'
                f'[[package]]\nname = "database-engine"\nversion = "{version}"\n')
        (self.root / "sdk/python/pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
        (self.root / "sdk/node/package.json").write_text(f'{{"version": "{version}"}}')
        (self.root / "apps/lens/Info.plist").write_bytes(plistlib.dumps({
            "CFBundleVersion": "15", "CFBundleShortVersionString": version.partition("-")[0],
        }))

    def check(self, *flags):
        return subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), *flags],
                              capture_output=True, text=True)

    def test_release_and_prerelease(self):
        for version in ("0.9.0", "0.9.0-rc.1"):
            with self.subTest(version=version):
                self.populate(version)
                result = self.check()
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_candidate_and_release_require_complete_plan(self):
        path = self.root / "docs/RELEASE_PLAN.md"
        path.parent.mkdir()
        complete = "".join(f"- [x] <!-- acceptance:{key} --> Checked with evidence.\n"
                           for key in ("contracts", "durability", "cryptography", "distribution", "upgrade", "production"))
        crypto = "- [x] <!-- acceptance:cryptography --> Checked with evidence.\n"
        self.assertIn(crypto, complete)
        for version in ("1.0.0-rc.1", "1.0.0"):
            self.populate(version)
            path.unlink(missing_ok=True)
            self.assertIn("RELEASE_PLAN", self.check().stderr)
            for bad in ("", complete.replace(crypto, ""),
                        complete.replace(crypto, crypto.replace("[x]", "[ ]")),
                        complete.replace("[x]", "[ ]", 1), complete + complete,
                        complete.replace("contracts", "typo"), complete + "- [ ] Pending drill",
                        complete + "1. [ ] Pending drill", complete + "  2) [ ] Second drill"):
                with self.subTest(version=version, bad=bad):
                    path.write_text(bad)
                    result = self.check()
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("RELEASE_PLAN", result.stderr)
            path.write_text(complete)
            result = self.check()
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_qualification_permits_open_markers_only_on_numbered_candidates(self):
        path = self.root / "docs/RELEASE_PLAN.md"
        path.parent.mkdir()
        plan = "".join(f"- [ ] <!-- acceptance:{key} --> Pending drill.\n"
                       for key in ("contracts", "durability", "cryptography", "distribution", "upgrade", "production"))
        path.write_text(plan)
        for version in ("1.0.0", "1.0.0-rc", "1.0.0-rc.0", "1.0.0-rc.1.extra"):
            self.populate(version)
            self.assertNotEqual(self.check("--qualification").returncode, 0)
        self.populate("1.0.0-rc.1")
        self.assertEqual(self.check("--qualification").returncode, 0)
        for flags in ((), ("--check-1-0",), ("--qualification", "--check-1-0")):
            self.assertNotEqual(self.check(*flags).returncode, 0)
        for bad in (plan + plan, plan.replace("upgrade", "other"), plan.split("\n", 1)[1], ""):
            path.write_text(bad)
            self.assertNotEqual(self.check("--qualification").returncode, 0)

    def test_reports_every_stale_file(self):
        self.populate("0.9.0-rc.1")
        for name in ("Cargo.lock", "fuzz/Cargo.lock", "sdk/python/pyproject.toml", "sdk/node/package.json"):
            path = self.root / name
            path.write_text(path.read_text().replace("0.9.0-rc.1", "0.9.0"))
        (self.root / "apps/lens/Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "0.8.0"}))
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual({line.split(":")[0] for line in result.stderr.splitlines()}, {
            "Cargo.lock", "fuzz/Cargo.lock", "sdk/python/pyproject.toml", "sdk/node/package.json",
            "apps/lens/Info.plist",
        })

    def test_rejects_absent_or_ambiguous_lock_packages(self):
        self.populate()
        (self.root / "Cargo.lock").write_text('[[package]]\nname = "other"\nversion = "0.9.0"\n')
        with (self.root / "fuzz/Cargo.lock").open("a") as lock:
            lock.write('[[package]]\nname = "database-engine"\nversion = "0.9.0"\n')
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.count("expected exactly one database-engine package"), 2)

    def test_missing_or_invalid_metadata_fails_with_paths(self):
        self.populate()
        (self.root / "sdk/python/pyproject.toml").unlink()
        (self.root / "apps/lens/Info.plist").write_text("<plist>")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("sdk/python/pyproject.toml", result.stderr)
        self.assertIn("apps/lens/Info.plist", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()

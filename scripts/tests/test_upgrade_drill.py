import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upgrade_drill as drill


class UpgradeDrillHelpersTest(unittest.TestCase):
    def test_hash_tree_and_preservation_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "store"
            (root / "sub").mkdir(parents=True)
            (root / "a.bin").write_bytes(b"hello")
            (root / "sub" / "b.bin").write_bytes(b"\x00\xff")

            baseline = drill.hash_tree(root)
            self.assertEqual(sorted(baseline.keys()), ["a.bin", "sub/b.bin"])
            drill.assert_tree_unchanged("store", root, baseline)

            # Mutate content -> must fail preservation check.
            (root / "a.bin").write_bytes(b"HELLO")
            with self.assertRaisesRegex(AssertionError, "changed=\\['a.bin'\\]"):
                drill.assert_tree_unchanged("store", root, baseline)

            # Restore content, add extra file -> must fail preservation check.
            (root / "a.bin").write_bytes(b"hello")
            (root / "extra.tmp").write_bytes(b"x")
            with self.assertRaisesRegex(AssertionError, "added=\\['extra.tmp'\\]"):
                drill.assert_tree_unchanged("store", root, baseline)

    def test_hash_tree_rejects_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "store"
            root.mkdir()
            target = root / "real"
            target.write_text("ok", encoding="utf-8")
            (root / "link").symlink_to(target)
            with self.assertRaisesRegex(ValueError, "symlink"):
                drill.hash_tree(root)

    def test_safe_extract_tar_rejects_path_traversal(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:") as tar:
            info = tarfile.TarInfo("../escape.txt")
            data = b"nope"
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        buf.seek(0)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out"
            dest.mkdir()
            with tarfile.open(fileobj=buf, mode="r:") as tar:
                with self.assertRaisesRegex(ValueError, "Unsafe tar member"):
                    drill._safe_extract_tar(tar, dest)

    def test_command_record_redacts_scratch_paths(self):
        scratch = Path("/tmp/emda-upgrade-drill-xyz")
        rec = drill.CommandRecord(
            step="backup",
            command=[
                str(scratch / "target-base/debug/emda-server"),
                "encrypted-backup",
                str(scratch / "data/orig"),
            ],
            env_overrides={"CARGO_TARGET_DIR": str(scratch / "target-base")},
            returncode=0,
            duration_seconds=1.23456,
            stdout=f"ok in {scratch}/out",
            stderr="",
        )
        as_dict = rec.to_dict(scratch)
        self.assertEqual(
            as_dict["command"],
            ["<SCRATCH>/target-base/debug/emda-server", "encrypted-backup", "<SCRATCH>/data/orig"],
        )
        self.assertEqual(
            as_dict["env_overrides"]["CARGO_TARGET_DIR"],
            "<SCRATCH>/target-base",
        )
        self.assertEqual(as_dict["stdout"], "ok in <SCRATCH>/out")
        self.assertEqual(as_dict["duration_seconds"], 1.235)

    def test_build_project_spec_ordinary_and_economy(self):
        ordinary = drill.build_project_spec("ordinary", "11" * 32)
        self.assertNotIn("economy_data_bytes", ordinary)
        self.assertNotIn("store_key_file", ordinary)
        self.assertEqual(ordinary["credentials"][0]["role"], "admin")

        economy = drill.build_project_spec(
            "economy",
            "22" * 32,
            economy_bytes=4 * 1024 * 1024,
            economy_reclaim_max_grant_bytes=4 * 1024 * 1024,
        )
        self.assertEqual(economy["economy_data_bytes"], 4 * 1024 * 1024)
        self.assertEqual(economy["economy_reclaim_max_grant_bytes"], 4 * 1024 * 1024)
        self.assertNotIn("economy_documents", economy)

    def test_kv_boundary_dataset_covers_short_inline_and_heap_lengths(self):
        lengths = [len(k.encode("utf-8")) for k in drill.V050_KV_EXPECTED]
        self.assertTrue(any(n <= 15 for n in lengths), lengths)
        self.assertTrue(any(16 <= n <= 22 for n in lengths), lengths)
        self.assertIn(22, lengths)
        self.assertIn(23, lengths)
        self.assertTrue(any(n > 23 for n in lengths), lengths)

    def test_write_random_key_sets_0600_and_32_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_path = drill.write_random_key(Path(tmp) / "keys" / "archive.key")
            self.assertEqual(len(key_path.read_bytes()), 32)
            self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)

    def test_stage_git_archive_stages_head_without_worktree(self):
        repo_root = Path(__file__).resolve().parents[2]
        recorder: list[drill.CommandRecord] = []
        with tempfile.TemporaryDirectory() as tmp:
            # Single-commit CI checkouts have no historical tags. The full
            # compatibility drill resolves and requires v0.5.0 separately.
            dest = Path(tmp) / "candidate-src"
            drill.stage_git_archive(repo_root, "HEAD", dest, recorder)
            self.assertTrue((dest / "Cargo.toml").is_file())
            self.assertTrue((dest / "Cargo.lock").is_file())
            self.assertFalse((dest / ".git").exists())
            self.assertFalse((dest / "benchmarks").exists())
            self.assertTrue((dest / "sdk/python/emda_db.py").is_file())
            self.assertEqual(len(recorder), 1)
            self.assertEqual(recorder[0].returncode, 0)

    def test_format_summary_includes_snapshot_and_limitations(self):
        sample = {
            "status": "PASS",
            "snapshot": {
                "base_ref": "v0.5.0",
                "base_commit": "ec51c284",
                "candidate_ref": "HEAD",
                "candidate_commit": "32346ac4",
                "candidate_staged_via": "git archive --format=tar HEAD",
                "working_tree_dirty_excluded": False,
                "working_tree_modified_count": 0,
            },
            "environment": {
                "platform": "macOS",
                "machine": "arm64",
                "python": "3.15.2",
                "python_ssl": "OpenSSL 4.1.0",
                "rustc": "rustc 1.85.0",
            },
            "commands": [{}],
            "cleanup": {"keep_temp": False, "removed": True},
            "limitations_verified": [
                {"id": "econ-proj", "detail": "missing sql store"}
            ],
        }
        text = drill.format_summary(sample)
        self.assertIn("PASS", text)
        self.assertIn("ec51c284", text)
        self.assertIn("32346ac4", text)
        self.assertIn("econ-proj", text)


if __name__ == "__main__":
    unittest.main()

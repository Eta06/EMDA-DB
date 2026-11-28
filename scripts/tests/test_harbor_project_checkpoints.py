import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(DEPLOY))
from project_checkpoints import Catalog
from replica_follower import Follower, LifecycleError


class ProjectCheckpointTests(unittest.TestCase):
    def test_wait_verify_publish_select_and_prune(self):
        with tempfile.TemporaryDirectory() as fixture:
            root = Path(fixture)
            catalog_dir = root / "catalog"
            catalog_dir.mkdir(mode=0o700)
            followers = []
            for name in ("data", "sql"):
                path = root / name
                path.mkdir(mode=0o700)
                follower = Follower(path, path, None, 1000, 0)
                follower.archive(0).touch(mode=0o600)
                follower.archive(0).write_text(name)
                follower.publish(0, 5)
                followers.append(follower)

            verification_fails = False
            commands = []

            def call(command, *args, guard):
                os.fstat(guard)
                commands.append((command, args))
                if command == "encrypted-project-checkpoint-info":
                    return json.dumps({"data_log_bytes": 5, "sql_log_bytes": 8})
                if command == "encrypted-project-checkpoint-verify":
                    self.assertEqual((args[0] / "data.emda").read_text(), "data")
                    self.assertEqual((args[0] / "sql.emda").read_text(), "sql")
                    if verification_fails:
                        raise LifecycleError("mismatched lineage")
                return ""

            def fetch(start, target, cap, guard):
                self.assertEqual((start, cap), (0, 4096))
                os.fstat(guard)
                target.write_bytes(b"fixture manifest")
                return True

            catalog = Catalog(catalog_dir, call)
            with patch("project_checkpoints.time.time_ns", side_effect=[100, 200, 300]):
                self.assertEqual(catalog.tick(followers, fetch, 2, 1000)["status"], "waiting")
                with self.assertRaisesRegex(LifecycleError, "No retained checkpoint"):
                    catalog.restore(100, root / "restore", root / "key", 100, 1000)
                followers[1].publish(0, 8)
                self.assertEqual(catalog.tick(followers, fetch, 2, 1000),
                                 {"status": "retained", "observed_at_ns": 100})
                verification_fails = True
                with self.assertRaisesRegex(LifecycleError, "mismatched lineage"):
                    catalog.tick(followers, fetch, 2, 1000)
                self.assertEqual(catalog.restore(200, root / "restore", root / "key", 100, 1000),
                                 {"observed_at_ns": 100})
                self.assertEqual(commands[-1][1][0].parent.name, f"{100:020}")

                verification_fails = False
                self.assertEqual(catalog.tick(followers, fetch, 2, 1000)["observed_at_ns"], 200)
                self.assertEqual(catalog.tick(followers, fetch, 2, 1000)["observed_at_ns"], 300)
                self.assertEqual(catalog.restore(299, root / "restore", root / "key", 100, 1000),
                                 {"observed_at_ns": 200})
                with self.assertRaisesRegex(LifecycleError, "No retained checkpoint"):
                    catalog.restore(199, root / "restore", root / "key", 100, 1000)

            for follower in followers:
                follower.archive(0).unlink()
            self.assertEqual((catalog_dir / f"{200:020}" / "sql.emda").read_text(), "sql")

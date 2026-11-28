import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(DEPLOY))
import project_checkpoints
from project_checkpoints import Catalog
from replica_follower import Follower, LifecycleError


class ProjectCheckpointTests(unittest.TestCase):
    def test_status_prometheus_keeps_nonready_exit_and_omits_unknown_samples(self):
        with tempfile.TemporaryDirectory() as fixture:
            root = Path(fixture)
            args = ["project_checkpoints.py", str(root / "catalog"), "/bin/false",
                    str(root / "key"), "100", "status", str(root / "data"), str(root / "sql"),
                    "100", "60", "--prometheus", "library"]
            for name in ("catalog", "data", "sql"):
                (root / name).mkdir(mode=0o700)
            response = {"status": "no_recovery_point", "latest_age_ns": None, "retained": 0,
                        "available_bytes": 4096,
                        "followers": {"data": {"confirmed_log_bytes": 5, "bytes_behind_target": None},
                                      "sql": {"confirmed_log_bytes": 8, "bytes_behind_target": 2}}}
            with (patch.object(Catalog, "status", return_value=response), patch("project_checkpoints.os.umask"),
                  patch.object(sys, "argv", args), patch("sys.stdout", new_callable=io.StringIO) as output):
                self.assertEqual(project_checkpoints.main(), 2)
            text = output.getvalue()
            self.assertIn('emda_harbor_recovery_state{project="library",state="no_recovery_point"} 1\n', text)
            self.assertIn('emda_harbor_replica_bytes_behind_target{project="library",store="sql"} 2\n', text)
            self.assertNotIn("emda_harbor_recovery_point_age_seconds", text)
            self.assertNotIn('emda_harbor_replica_bytes_behind_target{project="library",store="data"}', text)
            destination = root / "checkpoint.prom"
            args.extend(["--prometheus-file", str(destination)])
            with (patch.object(Catalog, "status", return_value=response) as status,
                  patch("project_checkpoints.os.umask"), patch.object(sys, "argv", args),
                  patch("sys.stdout", new_callable=io.StringIO) as output,
                  patch("sys.stderr", new_callable=io.StringIO)):
                self.assertEqual(project_checkpoints.main(), 2)
                self.assertEqual(output.getvalue(), "")
                published = destination.read_bytes()
                self.assertIn(b'signal="checkpoint"', published)
                status.side_effect = LifecycleError("catalog unavailable")
                self.assertEqual(project_checkpoints.main(), 1)
                self.assertEqual(destination.read_bytes(), published)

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
                with patch("project_checkpoints.time.time_ns", return_value=110):
                    status = catalog.status(followers, 30)
                self.assertEqual(status["status"], "no_recovery_point")
                self.assertEqual(status["followers"]["sql"]["bytes_behind_target"], 3)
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

            for now, expected in [(295, "clock_regressed"), (320, "ready"),
                                  (321, "recovery_point_stale")]:
                with patch("project_checkpoints.time.time_ns", return_value=now):
                    status = catalog.status(followers, 20, scan_cap=1000)
                self.assertEqual(status["status"], expected)
                self.assertEqual(status["latest_age_ns"], now - 300)
                self.assertEqual(status["retained"], 2)
                self.assertEqual(status["followers"]["sql"]["bytes_behind_target"], 0)
                self.assertEqual(commands[-1][0], "encrypted-project-checkpoint-verify")
            verification_fails = True
            with self.assertRaisesRegex(LifecycleError, "mismatched lineage"):
                catalog.status(followers, 20, scan_cap=1000)

            for follower in followers:
                follower.archive(0).unlink()
            self.assertEqual((catalog_dir / f"{200:020}" / "sql.emda").read_text(), "sql")

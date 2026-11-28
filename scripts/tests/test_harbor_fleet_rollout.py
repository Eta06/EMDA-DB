import contextlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
from ebs_lifecycle import LifecycleError
from fleet_rollout import load_manifest, rollout
from route import control_server


class FleetRolloutTest(unittest.TestCase):
    def test_stops_at_unconfirmed_move_and_reports_confirmed_prefix(self):
        with tempfile.TemporaryDirectory(prefix="rollout-", dir="/tmp") as directory:
            root = Path(directory)
            manifest = root / "rollout.json"
            calls = []
            reports = []

            def route(project, epoch):
                def move(worker):
                    calls.append((project, worker))
                    if worker == "unready":
                        raise LifecycleError("Test readiness failed")
                    return {"owner": worker, "epoch": epoch}

                return SimpleNamespace(project=SimpleNamespace(config={"project": project}), move=move)

            with contextlib.ExitStack() as sockets:
                entries = []
                for project, worker in (("canary", "beta"), ("second", "unready"), ("third", "beta")):
                    path = root / (project + ".sock")
                    sockets.enter_context(control_server(path, route(project, 2)))
                    entries.append({"project": project, "worker": worker, "control": str(path)})
                manifest.write_text(json.dumps(entries))
                self.assertFalse(rollout(load_manifest(manifest), 3, reports.append))
                self.assertEqual(calls, [("canary", "beta"), ("second", "unready")])
                self.assertEqual(reports, [
                    {"project": "canary", "result": "ready", "owner": "beta", "epoch": 2},
                    {"project": "second", "result": "unconfirmed", "worker": "unready"},
                ])
                entries[1]["worker"] = "beta"
                manifest.write_text(json.dumps(entries[1:]))
                reports.clear()
                self.assertTrue(rollout(load_manifest(manifest), 3, reports.append))
                self.assertEqual([entry["project"] for entry in reports], ["second", "third"])

    def test_rejects_duplicate_project_or_control_before_rollout(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "rollout.json"
            entry = {"project": "first", "worker": "beta", "control": "/run/first/control.sock"}
            for change in ({"project": "second"}, {"control": "/run/second/control.sock"}):
                with self.subTest(change=change):
                    manifest.write_text(json.dumps([entry, entry | change]))
                    with self.assertRaisesRegex(LifecycleError, "distinct projects and"):
                        load_manifest(manifest)

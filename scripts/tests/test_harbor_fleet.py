import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(DEPLOY))
from fleet_lifecycle import FleetProject, LifecycleError


class FleetTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = {"project": "library", "workers": {"alpha": "10.0.0.2", "beta": "10.0.0.3"},
                       "timeout_seconds": 1}
        self.owner = None
        self.epoch = 0
        self.active = False
        self.fence = True
        self.drop_reply = False
        self.calls = []

    def call(self, request, timeout):
        self.assertGreater(timeout, 0)
        action, worker, epoch = (request[key] for key in ("action", "worker", "epoch"))
        self.calls.append((action, worker, epoch))
        if action == "claim" and (worker, epoch) != (self.owner, self.epoch):
            self.assertEqual(request["previous"], self.owner)
            self.assertEqual(epoch, self.epoch + 1)
            if not self.fence:
                raise LifecycleError("old writer still owns storage")
            self.active = False
            self.owner, self.epoch = worker, epoch
            if self.drop_reply:
                raise LifecycleError("reply lost after transfer")
        self.assertEqual((worker, epoch), (self.owner, self.epoch))
        self.active = action == "ensure"
        return {"epoch": epoch, "owner": worker, "active": self.active}

    def controller(self, provider=None):
        return FleetProject(self.config, self.root, provider or self.call)

    def test_unconfirmed_fence_and_lost_reply_never_start_a_second_owner(self):
        project = self.controller()
        self.assertEqual(project.operate("ensure", "alpha"), {"host": "10.0.0.2", "epoch": 1})
        self.fence = False
        with self.assertRaises(LifecycleError):
            project.operate("move", "beta")
        self.assertEqual(self.owner, "alpha")
        self.assertTrue(self.active)
        self.assertNotIn(("ensure", "beta", 2), self.calls)
        self.assertEqual(self.controller().operate("status"),
                         {"epoch": 2, "owner": "alpha", "target": "beta"})
        self.fence = True
        self.drop_reply = True
        with self.assertRaises(LifecycleError):
            self.controller().operate("move", "beta")
        self.assertFalse(self.active)
        self.assertNotIn(("ensure", "beta", 2), self.calls)
        self.assertEqual(self.controller().operate("ensure", "alpha"),
                         {"host": "10.0.0.3", "epoch": 2})
        self.controller().operate("sleep")
        self.assertFalse(self.active)

    def test_stale_provider_response_leaves_the_durable_intent_pending(self):
        project = self.controller(lambda *_: {"epoch": 0, "owner": "beta", "active": False})
        with self.assertRaises(LifecycleError):
            project.operate("ensure", "beta")
        self.assertEqual(project.operate("status"), {"epoch": 1, "owner": None, "target": "beta"})

    def test_controller_process_death_after_provider_claim_resumes_the_same_epoch(self):
        if os.name != "posix":
            self.skipTest("requires POSIX process groups")
        marker = self.root / "claimed"
        ready = self.root / "claim-synchronized"
        provider = self.root / "provider"
        provider.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys, time\n"
            f"marker = pathlib.Path({str(marker)!r})\n"
            f"ready = pathlib.Path({str(ready)!r})\n"
            "request = json.load(sys.stdin)\n"
            "if request['action'] == 'claim' and not marker.exists():\n"
            "    with marker.open('x') as file:\n"
            "        file.write(str(request['epoch']))\n"
            "        file.flush()\n"
            "        os.fsync(file.fileno())\n"
            "    directory = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY)\n"
            "    os.fsync(directory)\n"
            "    os.close(directory)\n"
            "    ready.touch()\n"
            "    time.sleep(30)\n"
            "assert int(marker.read_text()) == request['epoch']\n"
            "print(json.dumps({'owner':request['worker'], 'epoch':request['epoch'],\n"
            "                  'active':request['action'] == 'ensure'}))\n"
        )
        provider.chmod(0o700)
        config = self.root / "project.json"
        config.write_text(json.dumps(self.config | {
            "provider": str(provider), "max_volume_bytes": 1 << 20, "timeout_seconds": 10,
        }))
        command = [sys.executable, str(DEPLOY / "fleet_lifecycle.py"),
                   str(config), str(self.root)]
        with subprocess.Popen([*command, "move", "beta"], start_new_session=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as controller:
            try:
                deadline = time.monotonic() + 5
                while not ready.exists():
                    self.assertIsNone(controller.poll(), "controller exited before storage claim")
                    self.assertLess(time.monotonic(), deadline, "storage claim did not start")
                    time.sleep(0.02)
            finally:
                if controller.poll() is None:
                    os.killpg(controller.pid, signal.SIGKILL)
                controller.wait(timeout=5)
        status = subprocess.check_output([*command, "status"], timeout=5)
        self.assertEqual(json.loads(status), {"owner": None, "target": "beta", "epoch": 1})
        recovered = subprocess.check_output([*command, "move", "beta"], timeout=5)
        self.assertEqual(json.loads(recovered), {"host": "10.0.0.3", "epoch": 1})

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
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

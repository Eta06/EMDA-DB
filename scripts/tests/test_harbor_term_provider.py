import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "harbor"
sys.path.insert(0, str(DEPLOY))
from ebs_lifecycle import LifecycleError
from term_provider import operate


class FencedProviderTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = {"action": "fence", "project": "library", "worker": "alpha",
                       "epoch": 1, "controller_term": 10, "previous": None}

    def test_same_epoch_old_term_cannot_reach_backend_after_fence(self):
        backend = Mock(return_value={"epoch": 1, "owner": "alpha", "active": True})
        reply = operate(self.root, self.config, backend, 1)
        self.assertEqual(reply["controller_term"], 10)
        self.assertEqual(backend.call_args.args[0]["action"], "inspect")
        with self.assertRaisesRegex(LifecycleError, "old controller term"):
            operate(self.root, self.config | {"action": "sleep", "controller_term": 9}, backend, 1)
        self.assertEqual(backend.call_count, 1)

    def test_new_term_stays_durable_when_backend_is_uncertain(self):
        backend = Mock(side_effect=LifecycleError("inconclusive"))
        with self.assertRaisesRegex(LifecycleError, "inconclusive"):
            operate(self.root, self.config, backend, 1)
        with self.assertRaisesRegex(LifecycleError, "old controller term"):
            operate(self.root, self.config | {"action": "sleep", "controller_term": 9}, backend, 1)
        backend.side_effect = None
        backend.return_value = {"epoch": 1, "owner": "alpha", "active": True}
        self.assertEqual(operate(self.root, self.config, backend, 1)["controller_term"], 10)

    def test_term_directory_sync_failure_prevents_backend_call(self):
        backend = Mock(return_value={"epoch": 1, "owner": "alpha", "active": True})
        sync = os.fsync
        def sync_file_only(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("directory sync failed")
            sync(fd)
        with patch("term_provider.os.fsync", side_effect=sync_file_only):
            with self.assertRaisesRegex(OSError, "sync failed"):
                operate(self.root, self.config, backend, 1)
        backend.assert_not_called()
        self.assertEqual(operate(self.root, self.config, backend, 1)["controller_term"], 10)

    def test_claim_requires_confirmed_retirement_and_retries_without_refencing(self):
        claim = self.config | {"action": "claim", "worker": "beta", "epoch": 2, "previous": "alpha"}
        alpha = {"epoch": 1, "owner": "alpha", "active": False}
        beta = {"epoch": 2, "owner": "beta", "active": False}
        calls = []
        placement = alpha

        def backend(request, timeout, guard):
            nonlocal placement
            action = request["action"]
            calls.append((action, request["worker"], request["epoch"]))
            if action == "claim":
                placement = beta
                raise LifecycleError("claim applied but reply lost")
            return placement

        fence = Mock(return_value=alpha | {"active": True})
        with self.assertRaisesRegex(LifecycleError, "did not confirm retirement"):
            operate(self.root, claim, backend, 1, fence)
        self.assertEqual(calls, [("inspect", "beta", 2), ("inspect", "alpha", 1)])
        expected = {"action": "retire", "project": "library", "worker": "alpha", "epoch": 1,
                    "previous": None}
        self.assertEqual(fence.call_args.args[0], expected)

        fence.reset_mock()
        fence.return_value = alpha
        with self.assertRaisesRegex(LifecycleError, "reply lost"):
            operate(self.root, claim, backend, 1, fence)
        fence.assert_called_once()
        fence.reset_mock()
        released = Mock(side_effect=(beta, beta))
        response = operate(self.root, claim | {"controller_term": 11}, released, 1, fence)
        self.assertEqual(response, beta | {"controller_term": 11})
        fence.assert_not_called()

    def test_stale_claim_cannot_retire_a_different_export(self):
        claim = self.config | {"action": "claim", "worker": "beta", "epoch": 2, "previous": "alpha"}
        backend = Mock(return_value={"epoch": 3, "owner": "alpha", "active": True})
        fence = Mock()
        with self.assertRaisesRegex(LifecycleError, "did not confirm the previous owner"):
            operate(self.root, claim, backend, 1, fence)
        self.assertEqual([call.args[0]["action"] for call in backend.call_args_list],
                         ["inspect", "inspect"])
        fence.assert_not_called()

    def test_inflight_backend_pins_lock_after_wrapper_is_killed(self):
        backend = self.root / "backend"
        backend.write_text(
            f"#!{sys.executable}\n"
            "from pathlib import Path\n"
            "import json, sys, time\n"
            "req = json.load(sys.stdin)\n"
            "Path('started').touch()\n"
            "for _ in range(100):\n"
            "    if Path('release').exists(): break\n"
            "    time.sleep(0.05)\n"
            "print(json.dumps({'epoch':req['epoch'], 'owner':req['worker'], 'active':True}))\n"
        )
        backend.chmod(0o700)
        with subprocess.Popen([sys.executable, str(DEPLOY / "term_provider.py"),
                               str(self.root), str(backend)], cwd=self.root, stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as wrapper:
            try:
                wrapper.stdin.write(json.dumps(self.config).encode())
                wrapper.stdin.close()
                deadline = time.monotonic() + 3
                while not (self.root / "started").exists():
                    self.assertIsNone(wrapper.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                wrapper.kill()
                wrapper.wait(timeout=3)
                with self.assertRaisesRegex(LifecycleError, "Another operation"):
                    operate(self.root, self.config | {"controller_term": 11}, Mock(), 1)
            finally:
                (self.root / "release").touch()
        ready = Mock(return_value={"epoch": 1, "owner": "alpha", "active": True})
        deadline = time.monotonic() + 3
        while True:
            try:
                operate(self.root, self.config | {"controller_term": 11}, ready, 1)
                break
            except LifecycleError as error:
                self.assertIn("Another operation", str(error))
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)

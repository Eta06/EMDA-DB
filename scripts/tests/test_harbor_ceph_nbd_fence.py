import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
from ceph_nbd_fence import CephFence, retire, session_address
from ebs_lifecycle import LifecycleError


class CephGatewayFenceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.config = {"project": "library", "fsid": "c042db97-a1f3-4780-867f-961e7f2e4f06",
                       "ceph_config": "/config", "ceph_name": "client.fence",
                       "ceph_keyring": "/keyring", "image": "pool/library", "image_id": "abcd"}
        self.request = {"action": "retire", "project": "library", "worker": "alpha",
                        "epoch": 1, "previous": None}

    def test_retry_uses_recorded_session_after_uncertain_blocklist(self):
        address = "127.0.0.41:0/53"
        fence = Mock()
        fence.watcher.side_effect = [address, None, None]
        fence.blocklist.side_effect = [LifecycleError("reply lost"), None]
        with self.assertRaisesRegex(LifecycleError, "reply lost"):
            retire(self.directory, self.config, self.request, fence)
        record = json.loads((self.directory / "library.alpha.retirement").read_text())
        self.assertEqual(record["address"], address)
        self.assertEqual(retire(self.directory, self.config, self.request, fence),
                         {"epoch": 1, "owner": "alpha", "active": False})
        self.assertEqual([call.args for call in fence.blocklist.call_args_list],
                         [(address,), (address,)])

    def test_refuses_to_fence_an_unexpected_session(self):
        fence = Mock()
        fence.watcher.side_effect = ["127.0.0.41:0/53", "127.0.0.42:0/54"]
        with self.assertRaisesRegex(LifecycleError, "unexpected remaining writer"):
            retire(self.directory, self.config, self.request, fence)
        fence.stop.assert_called_once_with("library.alpha")
        fence.blocklist.assert_not_called()

    def test_independent_power_fence_must_confirm_the_same_owner_and_epoch(self):
        address = "127.0.0.41:0/53"
        fence = Mock()
        fence.watcher.side_effect = [address, None]
        power_off = Mock(return_value={"epoch": 2, "owner": "alpha", "active": False})
        with self.assertRaisesRegex(LifecycleError, "power fence was not confirmed"):
            retire(self.directory, self.config, self.request, fence, power_off)
        fence.stop.assert_not_called()
        fence.blocklist.assert_not_called()
        self.assertEqual(power_off.call_args.args[0], self.request | {"action": "power_off"})
        self.assertIsInstance(power_off.call_args.args[1], int)

        power_off.return_value = {"epoch": 1, "owner": "alpha", "active": False}
        self.assertEqual(retire(self.directory, self.config, self.request, fence, power_off),
                         power_off.return_value)
        fence.stop.assert_not_called()
        fence.blocklist.assert_called_once_with(address)

    def test_requires_safe_service_stop_policy(self):
        run = Mock(return_value=b"LoadState=loaded\nKillMode=process\nRestart=no\nSendSIGKILL=yes\n")
        with self.assertRaisesRegex(LifecycleError, "stop policy"):
            CephFence(self.config, run).stop("library.alpha")
        run.assert_called_once()

    def test_watcher_address_must_identify_a_specific_session(self):
        for address in ("127.0.0.1:0/0", "0.0.0.0:0/42", "127.0.0.1/32", "v2:[::]:0/42"):
            with self.subTest(address=address), self.assertRaises(LifecycleError):
                session_address(address)

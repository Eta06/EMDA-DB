from pathlib import Path
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
from ebs_lifecycle import LifecycleError
from quorum_authority import AuthorityConflict, Leadership, Placement
from quorum_fleet import FleetLeadership, QuorumFleetProject, quorum_project
from route import Route, relay


class QuorumFleetTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.clock = time.monotonic()
        self.authority = Mock()
        self.authority.now = time.monotonic
        self.authority.read.return_value = Placement(2, "alpha", "beta", 50)
        self.provider = Mock(side_effect=self.confirm)
        self.project = QuorumFleetProject(
            {"project": "library", "timeout_seconds": 3,
             "workers": {"alpha": "127.0.0.1", "beta": "127.0.0.2"}},
            Path(directory.name), self.provider, self.authority,
        )
        self.stop = threading.Event()
        self.leadership = FleetLeadership(self.authority, self.project.prepare, self.stop)
        self.project.leadership = self.leadership
        self.token = Leadership(31, 52, self.clock + 10)

    @staticmethod
    def confirm(payload, _):
        return {"epoch": payload["epoch"], "owner": payload["worker"],
                "controller_term": payload["controller_term"],
                "active": payload["action"] == "ensure"}

    def test_configurable_lease_keeps_defaults_and_rejects_invalid_timing(self):
        directory = self.project.state.parent
        files = {}
        for field in ("ca_file", "cert_file", "key_file"):
            path = directory / field
            path.touch(mode=0o600)
            files[field] = str(path)
        base = {"endpoints": ["https://etcd-a:2379", "https://etcd-b:2379", "https://etcd-c:2379"],
                "cluster_id": "123",
                "prefix": "/harbor", "controller": "first", **files}
        tls = Mock(verify_mode=ssl.CERT_REQUIRED, check_hostname=True)
        with patch("quorum_fleet.ssl.create_default_context", return_value=tls):
            def configured(**timing):
                return quorum_project(self.project.config | {"authority": base | timing},
                                      directory, self.provider).authority

            default = configured()
            self.assertEqual((default.ttl, default.margin), (20, 3))
            longer = configured(lease_ttl_seconds=45, lease_margin_seconds=5)
            self.assertEqual((longer.ttl, longer.margin), (45, 5))
            with self.assertRaisesRegex(ValueError, "lease timing"):
                configured(lease_ttl_seconds=5, lease_margin_seconds=5)

    def test_promotion_reconciles_same_epoch_before_opening_route(self):
        settings = {"preferred_worker": "alpha", "ready_timeout_seconds": 2, "port": 5021}
        route = Route(self.project, settings, lambda *_: True)
        with self.assertRaises(AuthorityConflict):
            route.open_endpoint()
        self.provider.assert_not_called()
        self.authority.confirm_fenced.return_value = Placement(2, "beta", None, 53)
        self.project.prepare(self.token)
        self.authority.confirm_fenced.assert_called_once_with(self.token, Placement(2, "alpha", "beta", 50))
        self.assertEqual(self.provider.call_args.args[0], {
            "action": "claim", "project": "library", "worker": "beta",
            "epoch": 2, "controller_term": 52, "previous": "alpha",
        })
        self.authority.read.return_value = Placement(2, "beta", None, 53)
        self.leadership.token = self.token
        self.assertEqual(route.open_endpoint(), ("127.0.0.2", 5021))
        self.assertEqual(self.provider.call_args.args[0]["action"], "ensure")
        self.leadership.token = Leadership(32, 53, self.clock + 10)
        self.provider.reset_mock()
        with self.assertRaises(AuthorityConflict):
            self.project.operate("sleep", term=52)
        self.provider.assert_not_called()
        self.leadership.token = None
        with self.assertRaises(AuthorityConflict):
            route.open_endpoint()

    def test_fence_accepts_live_owner_but_rejects_v1_provider(self):
        self.authority.read.return_value = Placement(1, "alpha", None, 51)
        self.provider.side_effect = None
        self.provider.return_value = {"epoch": 1, "owner": "alpha", "active": True}
        with self.assertRaises(LifecycleError):
            self.project.prepare(self.token)
        self.provider.return_value["controller_term"] = 52
        self.project.prepare(self.token)
        self.assertEqual(self.provider.call_args.args[0]["action"], "fence")
        self.authority.confirm_fenced.assert_not_called()

    def test_relay_stops_transferring_when_term_changes(self):
        self.leadership.token = self.token
        left, client = socket.socketpair()
        right, worker = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(client.close)
        self.addCleanup(right.close)
        self.addCleanup(worker.close)
        finished = threading.Event()

        def run():
            try:
                relay(left, right, 4, lambda: self.project.require_leadership(self.token.term).valid_until)
            except AuthorityConflict:
                finished.set()

        task = threading.Thread(target=run)
        task.start()
        try:
            worker.settimeout(2)
            client.sendall(b"before")
            self.assertEqual(worker.recv(64), b"before")
            self.leadership.token = Leadership(32, 53, self.clock + 10)
            self.assertTrue(finished.wait(1))
        finally:
            self.stop.set()
            task.join(3)
        self.assertFalse(task.is_alive())

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "harbor"))
from ebs_lifecycle import LifecycleError
from quorum_authority import AuthorityConflict, Leadership, Placement, QuorumAuthority, encode


class QuorumAuthorityTest(unittest.TestCase):
    def setUp(self):
        self.request = Mock()
        self.now = Mock(return_value=100)
        self.authority = QuorumAuthority(self.request, "/harbor/v1", "library", "controller", now=self.now)
        self.token = Leadership(31, 42, 107)

    def test_placement_intent_checks_lease_term_and_revision(self):
        self.request.return_value = {"succeeded": True, "header": {"revision": "44"}}
        original = Placement(7, "alpha", None, 43)
        pending = self.authority.record_intent(self.token, original, "beta")
        self.assertEqual(pending, Placement(8, "alpha", "beta", 44))
        path, payload = self.request.call_args.args
        self.assertEqual(path, "/v3/kv/txn")
        self.assertEqual(payload["compare"], [
            {"key": self.authority.leader, "target": "CREATE", "result": "EQUAL", "create_revision": "42"},
            {"key": self.authority.leader, "target": "LEASE", "result": "EQUAL", "lease": "31"},
            {"key": self.authority.placement, "target": "MOD", "result": "EQUAL", "mod_revision": "43"},
        ])
        self.assertNotIn("lease", payload["success"][0]["request_put"])

        self.request.return_value = {"succeeded": False}
        with self.assertRaises(AuthorityConflict):
            self.authority.confirm_fenced(self.token, pending)
        self.now.return_value = self.token.valid_until
        self.request.reset_mock()
        with self.assertRaises(AuthorityConflict):
            self.authority.confirm_fenced(self.token, pending)
        self.request.assert_not_called()

    def test_election_loser_revokes_unused_lease(self):
        self.request.side_effect = [{"ID": "-31", "TTL": "10"}, {"succeeded": False}, {}]
        self.assertIsNone(self.authority.acquire())
        self.request.assert_called_with("/v3/lease/revoke", {"ID": "-31"})

    def test_renewal_cannot_revive_replaced_controller(self):
        self.request.side_effect = [
            {"ID": "31", "TTL": "10"},
            {"kvs": [{"key": self.authority.leader, "lease": "32", "create_revision": "45"}]},
        ]
        with self.assertRaises(AuthorityConflict):
            self.authority.renew(self.token)

    def test_durable_placement_rejects_missing_revision_or_lease_attachment(self):
        data = encode(json.dumps({"version": 1, "epoch": 9, "owner": "alpha", "target": None}))
        row = {"key": self.authority.placement, "value": data, "mod_revision": "15"}
        self.request.return_value = {"kvs": [row]}
        self.assertEqual(self.authority.read(), Placement(9, "alpha", None, 15))
        for bad in (row | {"mod_revision": "0"}, row | {"lease": "31"}):
            self.request.return_value = {"kvs": [bad]}
            with self.assertRaises(LifecycleError):
                self.authority.read()

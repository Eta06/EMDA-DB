"""Offline checks of inventory binding. gh performs the signature verification."""
import base64
import hashlib
import json
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import release_signers as signers


class Inventory(unittest.TestCase):
    def setUp(self):
        kid = base64.b64encode(hashlib.sha256(b"log").digest()).decode()
        self.log = dict(logId=dict(keyId=kid), baseUrl="https://log.test",
                        publicKey=dict(rawBytes="bG9n", keyDetails="test"), hashAlgorithm="test")
        cert = dict(rawBytes="YQ==")
        self.ca = dict(certChain=dict(certificates=[cert, cert]), uri="https://issuer.test")
        self.roots = [dict(tlogs=[self.log], certificateAuthorities=[self.ca])]
        self.material = dict(certificate=cert, timestampVerificationData={},
                             tlogEntries=[dict(logId=dict(keyId=kid), integratedTime="123", logIndex="42")])
        self.timestamps = [dict(type="Tlog", uri=self.log["baseUrl"])]
        self.result = dict(attestation=dict(bundle=dict(verificationMaterial=self.material)),
                           verificationResult=dict(verifiedTimestamps=self.timestamps))

    def inspect(self, exit_code=0):
        with tempfile.TemporaryDirectory() as d, patch.object(signers, "describe", return_value={}), \
                patch.object(signers.subprocess, "run") as verify:
            verify.return_value.returncode = exit_code
            result = signers.inventory(self.result, self.roots, Path(d))
            args = verify.call_args.args[0]
            self.assertEqual(args[args.index("-attime") + 1], "123")
            return result

    def test_unique_chain_at_integration_time(self):
        self.assertEqual(self.inspect()["log"]["index"], "42")
        with self.assertRaises(ValueError):
            self.inspect(1)
        self.roots[0]["certificateAuthorities"].append(self.ca)
        with self.assertRaises(ValueError):
            self.inspect()

    def test_wrong_log_key(self):
        self.log["publicKey"]["rawBytes"] = "YQ=="
        with self.assertRaises(ValueError):
            self.inspect()

    def test_wrong_log_uri_and_missing_timestamps(self):
        self.timestamps[0]["uri"] = "https://other.test"
        with self.assertRaises(ValueError):
            self.inspect()
        self.timestamps.clear()
        with self.assertRaises(ValueError):
            self.inspect()

    def test_unsupported_timestamp_and_duplicate_entry(self):
        self.material["timestampVerificationData"] = {"rfc3161Timestamps": [{}]}
        with self.assertRaises(ValueError):
            self.inspect()
        self.material["timestampVerificationData"] = {}
        self.material["tlogEntries"] *= 2
        with self.assertRaises(ValueError):
            self.inspect()

class IdentityControls(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.command = ["gh", "attestation", "verify", "asset", "--source-ref", "refs/tags/v1",
                        "--source-digest", "a" * 40, "--signer-digest", "a" * 40,
                        "--signer-workflow", "Eta06/EMDA-DB/.github/workflows/release.yml",
                        "--custom-trusted-root", "trust.jsonl", "--format", "json"]
        self.results = [dict(attestation=dict(bundle={"marker": "verified"}))]
        self.good = json.dumps(self.results)
        self.failures = [
            "Error: expected SourceRepositoryRef to be refs/heads/emda-release-control, got refs/tags/v1",
            f"Error: expected SourceRepositoryDigest to be {'0' * 40}, got {'a' * 40}",
            f"Error: expected BuildSignerDigest to be {'0' * 40}, got {'a' * 40}",
            'Error: verifying with issuer "sigstore.dev"',
        ]

    def replay(self, *, status=1, final=None):
        replies = [subprocess.CompletedProcess([], status, "", line) for line in self.failures]
        with patch.object(signers, "run", side_effect=[self.good, final or self.good]) as success, \
                patch.object(signers.subprocess, "run", side_effect=replies) as trial:
            evidence = signers.check_identity(self.command, self.results, self.folder)
            self.assertEqual(success.call_count, 2)
            expected = [*self.command, "--bundle", self.folder / "verified.json"]
            self.assertEqual(json.loads(expected[-1].read_text()), {"marker": "verified"})
            for call in success.call_args_list:
                self.assertEqual(list(call.args), expected)
            for call, (flag, refusal) in zip(trial.call_args_list, evidence[0]["refused"].items()):
                changed = expected.copy()
                changed[changed.index(flag) + 1] = refusal["value"]
                self.assertEqual(call.args[0], changed)
            return evidence

    def test_four_isolated_refusals_for_the_same_verified_bundle(self):
        self.assertEqual(len(self.replay()[0]["refused"]), 4)

    def test_wrong_identity_accepted_or_unrelated_failure(self):
        for status in (0, 2):
            with self.assertRaises(ValueError):
                self.replay(status=status)
        self.failures[-1] = "Error: bundle file extension not supported"
        with self.assertRaises(ValueError):
            self.replay()

    def test_changed_bundle_invalidates_evidence(self):
        with self.assertRaises(ValueError):
            self.replay(final='[{"attestation":{"bundle":{}}}]')

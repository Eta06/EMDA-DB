"""Offline checks of inventory binding. gh performs the signature verification."""
import base64
import hashlib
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

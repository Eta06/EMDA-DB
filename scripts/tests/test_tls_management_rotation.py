from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
import tls_management_rotation as management  # noqa: E402

rotation = management.rotation


def raising(error):
    def operation():
        raise error
    return operation


def alert(reason):
    error = ssl.SSLError("alert")
    error.reason = reason
    return error


def untrusted(code):
    error = ssl.SSLCertVerificationError("verification failed")
    error.verify_code, error.reason = code, "CERTIFICATE_VERIFY_FAILED"
    return error


class RefusalTest(unittest.TestCase):
    def test_alert_accepts_both_openssl_spellings(self):
        for prefix in ("SSLV3", "TLS"):
            management.expect_alert(raising(alert(f"{prefix}_ALERT_UNSUPPORTED_CERTIFICATE")),
                                    "TLS_ALERT_UNSUPPORTED_CERTIFICATE")

    def test_alert_requires_the_exact_reason(self):
        for error in (alert("TLSV1_ALERT_DECRYPT_ERROR"), alert(None), untrusted(20),
                      ConnectionResetError(), TimeoutError()):
            with self.subTest(error=error), self.assertRaises(type(error)):
                management.expect_alert(raising(error), "TLSV1_ALERT_UNKNOWN_CA")

    def test_untrusted_requires_the_exact_code(self):
        management.expect_untrusted(raising(untrusted(20)), 20)
        for error in (untrusted(7), alert("TLSV1_ALERT_UNKNOWN_CA"), ConnectionRefusedError()):
            with self.subTest(error=error), self.assertRaises(type(error)):
                management.expect_untrusted(raising(error), 20)

    def test_acceptance_fails(self):
        for check, expected in ((management.expect_alert, "TLSV1_ALERT_UNKNOWN_CA"),
                                (management.expect_untrusted, 20)):
            with self.subTest(check=check), self.assertRaisesRegex(RuntimeError, "accepted"):
                check(lambda: None, expected)


class ListTest(unittest.TestCase):
    def test_requires_success_and_exact_keys(self):
        management.check_list({"ok": True, "result": [{"id": "reader"}]}, ["reader"])
        for response in ({"ok": False, "error": "unauthorized"}, {"ok": True, "result": []},
                         {"ok": True, "result": [{"id": "reader"}, {"id": "writer"}]}):
            with self.subTest(response), self.assertRaisesRegex(RuntimeError, "key list"):
                management.check_list(response, ["reader"])


class ChainTest(unittest.TestCase):
    """Issue real chains. The first tests use OpenSSL alone, without the gateway."""

    @classmethod
    def setUpClass(cls):
        supported, note = rotation.drill.check_hybrid_tls_support()
        if not supported:
            raise unittest.SkipTest(note)
        homebrew = Path("/opt/homebrew/bin/openssl")
        openssl = str(homebrew) if homebrew.exists() else shutil.which("openssl")
        algorithms = openssl and subprocess.run(
            [openssl, "list", "-signature-algorithms"], capture_output=True, text=True).stdout
        if "ML-DSA-65" not in (algorithms or "").upper():
            raise unittest.SkipTest("OpenSSL lacks ML-DSA-65")
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.openssl = openssl
        cls.root = Path(scratch.name).resolve()
        cls.server = rotation.issue_chain(openssl, cls.root / "server", "server")
        cls.client, cls.wrong_purpose = management.issue_client_chain(openssl, cls.root / "client", "client")
        cls.other, _ = management.issue_client_chain(openssl, cls.root / "other", "other")

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_management_cost_compares_both_identities(self):
        script = Path(__file__).resolve().parents[1] / "benchmarks/tls_management_cost.py"
        report = json.loads(subprocess.check_output(
            [sys.executable, "-B", "-W", "error", script, "--openssl", self.openssl, "--samples", "1"],
            timeout=60))
        gateways = report["gateways"]
        p256, ml = "ecdsa_secp256r1_sha256", "mldsa65"
        self.assertEqual([g["signature"] for g in gateways], [p256, ml, ml, p256])
        for gateway in gateways:
            sample, = gateway["samples"]
            for field in ("client_to_server_bytes", "server_to_client_bytes", "total_us"):
                self.assertGreater(sample[field], 0)

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_client_chain_revocation_and_atomic_reload(self):
        home = rotation.drill.make_private_dir(self.root / "revocation")
        lists = rotation.chain_lists(self.openssl, home, self.client, self.other)
        gateway = management.Gateway(Path(os.environ["EMDA_SERVER"]).resolve(), home / "gateway",
                                     self.server, self.client.root.read_bytes())
        manager = management.Manager(0, gateway.issue_account(), home)
        config = json.loads(gateway.config.read_text())
        leaf, issuer = gateway.root / "leaf.der", gateway.root / "issuer.der"

        def install(path, name):
            management.publish(path, Path(lists[name]).read_bytes())

        def accepted():
            response, _ = manager.call(self.server.root, self.server, self.client, {"op": "list"})
            management.check_list(response, [])

        def refused(alert):
            management.expect_alert(lambda: manager.greet(self.server.root, self.client), alert)

        install(leaf, "leaf")
        install(issuer, "root")
        for options in (dict(client_issuer_crl=issuer.name),
                        dict(client_crl=leaf.name, client_issuer_crl=None),
                        dict(client_crl=leaf.name, client_issuer_crl=leaf.name),
                        dict(client_crl=leaf.name, client_issuer_crl="missing.der")):
            with self.subTest(options=options):
                gateway.save(gateway.config, dict(config, **options))
                result = subprocess.run(gateway.command, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 1)
                self.assertFalse(result.stdout)
        # A leaf CRL alone must not silently disable intermediate checks.
        gateway.save(gateway.config, dict(config, client_crl=leaf.name))
        with ExitStack() as stack:
            manager.port = gateway.start(stack)
            refused("TLSV1_ALERT_UNKNOWN_CA")

        gateway.save(gateway.config, dict(config, client_crl=leaf.name, client_issuer_crl=issuer.name))
        with ExitStack() as stack:
            manager.port = gateway.start(stack)
            accepted()
            for path, name, alert in (
                (leaf, "revoked_leaf", "TLS_ALERT_CERTIFICATE_REVOKED"),
                (issuer, "revoked_ca", "TLS_ALERT_CERTIFICATE_REVOKED"),
                (leaf, "stale_leaf", "TLSV1_ALERT_UNKNOWN_CA"),
                (issuer, "stale_ca", "TLSV1_ALERT_UNKNOWN_CA"),
                (issuer, "foreign", "TLSV1_ALERT_UNKNOWN_CA"),
                (issuer, "damaged", "TLS_ALERT_HANDSHAKE_FAILURE"),
            ):
                with self.subTest(name=name):
                    install(path, name)
                    gateway.reload()
                    refused(alert)
                    install(path, "leaf" if path == leaf else "root")
                    gateway.reload()
                    accepted()

            # Neither half of a failed replacement should become active.
            install(leaf, "revoked_leaf")
            for bad in (b"", b"broken", leaf.read_bytes(), bytes(1024*1024 + 1)):
                management.publish(issuer, bad)
                gateway.reload(success=False)
                accepted()
            install(issuer, "root")
            gateway.reload()
            refused("TLS_ALERT_CERTIFICATE_REVOKED")
            install(leaf, "leaf")
            issuer.unlink()
            gateway.reload(success=False)
            refused("TLS_ALERT_CERTIFICATE_REVOKED")
            install(issuer, "root")
            gateway.reload()
            accepted()

    def verify_client(self, client, certs):
        """Let an OpenSSL server judge the same chains the probe presents."""
        path = self.root / "presented.pem"
        path.write_bytes(rotation.bundle(*certs))
        receiver = rotation.pilot.tls_context(ssl.PROTOCOL_TLS_SERVER)
        receiver.load_cert_chain(self.server.leaf, self.server.key)
        receiver.verify_mode = ssl.CERT_REQUIRED
        receiver.load_verify_locations(cafile=self.client.root)
        sender = rotation.pilot.tls_context(ssl.PROTOCOL_TLS_CLIENT)
        sender.check_hostname, sender.verify_mode = False, ssl.CERT_NONE
        sender.load_cert_chain(path, client.key)
        to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
        near = sender.wrap_bio(to_client, to_server)
        far = receiver.wrap_bio(to_server, to_client, server_side=True)
        for peer in (near, far):
            with self.assertRaises(ssl.SSLWantReadError):
                peer.do_handshake()
        near.do_handshake()
        far.do_handshake()
        return far

    def test_complete_client_chain(self):
        peer = self.verify_client(self.client, (self.client.leaf, self.client.intermediate))
        self.assertEqual(peer.get_verified_chain(), self.client.ders())
        self.assertEqual(peer.client_sigalg(), rotation.SIGALG)

    def test_broken_client_paths_have_distinct_errors(self):
        cases = [(name, self.client, certs, code)
                 for name, certs, code in rotation.broken_paths(self.client, self.other)]
        cases += [
            ("other root", self.other, (self.other.leaf, self.other.intermediate), rotation.UNKNOWN_ISSUER),
            # X509_V_ERR_INVALID_PURPOSE: this leaf only allows serverAuth.
            ("wrong purpose", self.wrong_purpose,
             (self.wrong_purpose.leaf, self.wrong_purpose.intermediate), 26),
        ]
        for name, client, certs, code in cases:
            with self.subTest(name), self.assertRaises(ssl.SSLCertVerificationError) as caught:
                self.verify_client(client, certs)
            self.assertEqual(caught.exception.verify_code, code)

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_running_gateway_stops_at_unused_overlap_expiry(self):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        issuer = self.other.root.parent
        short = self.root / "short.pem"
        end = int(time.time()) + 5
        rotation.pilot.run(self.openssl, "x509", "-req", "-in", issuer / "root.csr",
                           "-signkey", self.other.root.with_suffix(".key"), "-out", short,
                           "-extfile", issuer / "chain.cnf", "-extensions", "ca",
                           "-not_before", "200101000000Z", "-not_after",
                           time.strftime("%Y%m%d%H%M%SZ", time.gmtime(end)))
        gateway = management.Gateway(binary, self.root / "timed", self.server,
                                     rotation.bundle(self.client.root, short))
        manager = management.Manager(0, gateway.issue_account(), self.root)

        def read():
            response, _ = manager.call(self.server.root, self.server, self.client, {"op": "list"})
            management.check_list(response, [])

        with ExitStack() as stack:
            manager.port = gateway.start(stack)
            read()
            time.sleep(max(0, end + 0.1 - time.time()))
            # TLS 1.3 can finish client-side before the server rejects the
            # certificate. Require prompt closure without sending a request.
            try:
                with manager.connect(self.server.root, self.client) as stream:
                    stream.settimeout(2)
                    self.assertEqual(stream.recv(1), b"")
            except (ssl.SSLEOFError, ConnectionResetError, BrokenPipeError):
                pass
            self.assertIsNone(gateway.proc.poll())
            rotation.publish(gateway.client_ca, self.client.root.read_bytes())
            gateway.reload()
            read()

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_unusable_files_stop_gateway_startup(self):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        root = self.client.root.read_bytes()
        for name, client_ca, key in (
            ("good", root, self.server.key),
            ("mismatched key", root, self.client.key),
            ("expired", self.client.expired_root.read_bytes(), self.server.key),
            ("expired overlap", root + self.other.expired_root.read_bytes(), self.server.key),
            ("empty client CA", b"", self.server.key),
            ("truncated client CA", root + self.other.root.read_bytes()[:-200], self.server.key),
            ("missing client CA", None, self.server.key),
        ):
            with self.subTest(name):
                gateway = management.Gateway(binary, self.root / name.replace(" ", "-"),
                                             self.server, client_ca or b"")
                rotation.publish(gateway.key, key.read_bytes())
                if client_ca is None:
                    gateway.client_ca.unlink()

                def launch():
                    with ExitStack() as stack:
                        gateway.start(stack)

                if name == "good":
                    launch()
                else:
                    with self.assertRaisesRegex(RuntimeError, "exited with status 1"):
                        launch()


if __name__ == "__main__":
    unittest.main()

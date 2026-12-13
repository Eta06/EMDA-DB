"""Local publisher → Python client and fixed Harbor route, with real TLS."""
from contextlib import ExitStack
import os
from pathlib import Path
import ssl
import tempfile
import threading
import unittest

from scripts import publish_crl as publisher
from scripts.benchmarks import tls_identity_pilot as pilot


@unittest.skipUnless(os.getenv("EMDA_SERVER"), "requires a built server")
class RolloutTest(unittest.TestCase):
    def test_p256(self):
        self.exercise(pilot.P256)

    def test_ml_dsa_65(self):
        self.exercise(pilot.ML_DSA)

    def exercise(self, algorithm):
        drill = pilot.drill
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        sdk = drill.load_sdk(pilot.ROOT)
        openssl = publisher.default_openssl()
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            config = root / "cert.cnf"
            config.write_text(pilot.CERT_CONFIG, encoding="ascii")

            def issue(name):
                return pilot.issue_identity(openssl, config, drill.make_private_dir(root / name), algorithm)

            ca, sibling, sibling_key = issue("worker")
            front_ca, front, front_key = issue("front")
            revoked, revoked_key = pilot.revocation_fixture(openssl, root, config, ca, algorithm)
            bundle, route = root / "trust.pem", root / "worker.der"

            def publish(name, *, initial=False, refused=False):
                for path, fmt in ((bundle, "pem-bundle"), (route, "der")):
                    args = dict(crl_path=root / (name + ".crl"), ca_path=ca,
                                target_path=path, fmt=fmt, initial=initial, openssl=openssl)
                    if refused:
                        prior = path.read_bytes()
                        with self.assertRaisesRegex(publisher.PublishError, "stale rollback"):
                            publisher.publish_crl(**args)
                        self.assertEqual(path.read_bytes(), prior)
                    else:
                        publisher.publish_crl(**args)

            project, token = "rollout", os.urandom(32).hex()
            spec = drill.build_project_spec(project, token, economy_bytes=32 << 20)
            data = drill.make_private_dir(root / "data")

            def worker(stack, cert, key):
                path = drill.write_server_config(root / "server.json", data_root=data,
                    tls_cert=cert, tls_key=key, projects=[spec])
                return drill.start_server(stack, binary, path, project, [])[1]

            def direct(port):
                return sdk.Client(host="127.0.0.1", port=port, server_name="localhost",
                    ca_file=bundle, check_server_crl=True, project=project,
                    credential="operator", token=token)

            def ingress(stack, port, connected):
                directory = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp"))).resolve()
                public = pilot.start_ingress(stack, binary, directory, port, ca, [spec],
                    ingress_identity=(front, front_key), worker_crl=route, on_connect=connected.set)
                return drill.make_client(sdk, port=public, project=project, token=token, ca_file=front_ca)

            publish("before", initial=True)
            marker = os.urandom(32)
            with ExitStack() as stack:
                port = worker(stack, revoked, revoked_key)
                client = direct(port)
                client.kv_put("marker", marker)
                with ExitStack() as old:
                    proxy = ingress(old, port, threading.Event())
                    self.assertEqual(proxy.kv_get("marker"), marker)
                    publish("current")
                    publish("before", refused=True)
                    # The running ingress retains its loaded worker trust.
                    self.assertEqual(proxy.kv_get("marker"), marker)
                # New client and new session on a previously constructed client.
                for connect in (lambda: direct(port).kv_get("marker"), client.open_session):
                    with self.assertRaises(sdk.ConnectError) as error:
                        connect()
                    cause = error.exception.__cause__
                    self.assertIsInstance(cause, ssl.SSLCertVerificationError)
                    self.assertEqual(cause.verify_code, 23)
                connected = threading.Event()
                proxy = ingress(stack, port, connected)
                with self.assertRaises(sdk.ServerError) as error:
                    proxy.kv_put("marker", b"unexpected")
                self.assertEqual(error.exception.code, "unavailable")
                self.assertTrue(connected.is_set())
            # Reopen the same store with the unrevoked sibling. Both checks
            # require the original bytes, including after the refused write.
            with ExitStack() as stack:
                port = worker(stack, sibling, sibling_key)
                self.assertEqual(direct(port).kv_get("marker"), marker)
                self.assertEqual(ingress(stack, port, threading.Event()).kv_get("marker"), marker)

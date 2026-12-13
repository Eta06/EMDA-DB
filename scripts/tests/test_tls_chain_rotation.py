from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
import tls_chain_rotation as rotation  # noqa: E402

POLICY = b"emda-server credential policy reloaded\n"
GOOD = b"emda-server listener TLS configuration reloaded\n"
BAD = b"emda-server listener TLS reload failed, keeping previous configuration\n"


def verification_error(code):
    error = ssl.SSLCertVerificationError("verification failed")
    error.verify_code = code
    return error


class ClientReceiptTest(unittest.TestCase):
    def test_successful_exit_requires_matching_stage_and_result(self):
        listener = SimpleNamespace(port=1234, label="direct")
        for line in ("", "PASSED direct old Rust client marker read",
                     "REJECTED direct new Rust client missing (expected)"):
            command = [sys.executable, "-c", f"print({line!r})"]
            with self.subTest(line=line), self.assertRaisesRegex(RuntimeError, "Missing client receipt"):
                rotation.check_clients([("Rust client", command)], listener, "unused",
                                       "root.pem", b"marker", "new")

    def test_expiry_uses_the_helpers_own_case(self):
        listener = SimpleNamespace(port=1234, label="direct")
        helper = ("import json, sys; p = json.load(sys.stdin); assert p['rotation'] == 'expired'; "
                  "print('REJECTED', p['label'], 'Rust client', sys.argv[1], '(expected)')")
        for case in ("expired", "missing"):
            def check():
                rotation.check_clients([("Rust client", [sys.executable, "-c", helper, case])], listener,
                                       "unused", "root.pem", b"marker", "expired intermediate", "expired")
            with self.subTest(case):
                if case == "expired":
                    with redirect_stdout(io.StringIO()):
                        check()
                else:
                    with self.assertRaisesRegex(RuntimeError, "Missing client receipt"):
                        check()


class ReloadTest(unittest.TestCase):
    def setUp(self):
        read, self.write = os.pipe()
        stderr = os.fdopen(read)
        self.addCleanup(stderr.close)
        self.addCleanup(lambda: self.write is None or os.close(self.write))
        self.listener = rotation.Listener("test", SimpleNamespace(stderr=stderr), 0, None, None)

    def wait(self, success):
        self.listener.await_reload(success=success, timeout=0.05)

    def test_skips_policy_lines_and_keeps_later_results(self):
        os.write(self.write, POLICY + GOOD + POLICY + BAD)
        self.wait(True)
        self.wait(False)

    def test_joins_partial_lines(self):
        os.write(self.write, POLICY + GOOD[:20])
        with self.assertRaisesRegex(RuntimeError, "did not acknowledge"):
            self.wait(True)
        os.write(self.write, GOOD[20:])
        self.wait(True)

    def test_rejects_the_opposite_outcome(self):
        for line, success in ((GOOD, False), (BAD, True)):
            os.write(self.write, line)
            with self.assertRaisesRegex(RuntimeError, "unexpected reload outcome"):
                self.wait(success)

    def test_policy_reload_alone_is_not_an_acknowledgement(self):
        os.write(self.write, POLICY)
        with self.assertRaisesRegex(RuntimeError, "did not acknowledge"):
            self.wait(True)

    def test_reports_exit(self):
        os.close(self.write)
        self.write = None
        with self.assertRaisesRegex(RuntimeError, "exited"):
            self.wait(True)


class RefusalTest(unittest.TestCase):
    class ConnectError(Exception):
        pass

    def refuse(self, cause, code=20):
        def open_session():
            raise self.ConnectError() from cause

        rotation.expect_refusal(SimpleNamespace(ConnectError=self.ConnectError),
                                SimpleNamespace(open_session=open_session), code)

    def test_requires_the_exact_verification_error(self):
        self.refuse(verification_error(20))
        for cause in (verification_error(7), ConnectionRefusedError(), ssl.SSLError("alert")):
            with self.subTest(cause=cause), self.assertRaises(self.ConnectError):
                self.refuse(cause)

    def test_acceptance_fails(self):
        client = SimpleNamespace(open_session=lambda: tempfile.SpooledTemporaryFile())
        with self.assertRaisesRegex(RuntimeError, "accepted"):
            rotation.expect_refusal(SimpleNamespace(ConnectError=self.ConnectError), client, 20)


class UnavailableTest(unittest.TestCase):
    """A refused worker must be contacted once and reported as `unavailable`."""

    class ServerError(Exception):
        def __init__(self, code):
            super().__init__(code)
            self.code = code

    def expect(self, code, connections=1):
        contacts = [None]

        def operation(_session):
            contacts.extend([None] * connections)
            if code:
                raise self.ServerError(code)

        rotation.expect_unavailable(SimpleNamespace(ServerError=self.ServerError),
                                    SimpleNamespace(open_session=tempfile.SpooledTemporaryFile),
                                    contacts, operation)

    def test_requires_the_exact_error(self):
        self.expect("unavailable")
        for code in ("outcome_unknown", "unauthorized", "busy"):
            with self.subTest(code), self.assertRaises(self.ServerError):
                self.expect(code)

    def test_forwarding_fails(self):
        with self.assertRaisesRegex(RuntimeError, "forwarded"):
            self.expect(None)

    def test_requires_one_worker_connection(self):
        for connections in (0, 2):
            with self.subTest(connections), self.assertRaisesRegex(RuntimeError, "expected 1"):
                self.expect("unavailable", connections)


class PublishTest(unittest.TestCase):
    def test_replaces_the_file_privately(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "live.pem"
            path.write_bytes(b"old")
            with path.open("rb") as previous:
                rotation.publish(path, b"new")
                self.assertEqual(previous.read(), b"old")
            self.assertEqual(path.read_bytes(), b"new")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual([p.name for p in Path(scratch).iterdir()], ["live.pem"])


class ChainTest(unittest.TestCase):
    """Check the fixtures against OpenSSL alone, without the server under test."""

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
        cls.root, cls.openssl = Path(scratch.name).resolve(), openssl
        cls.old, cls.new = (rotation.issue_chain(openssl, cls.root / name, name) for name in ("old", "new"))

    def crls(self, home):
        def lists(issuer, subject):
            directory = home / (issuer.stem + "-crls")
            directory.mkdir()
            index = directory / "index"
            index.touch()
            number = directory / "number"
            number.write_text("01\n")
            config = directory / "ca.cnf"
            config.write_text(f"""[ca]
default_ca = test
[test]
certificate = {issuer}
private_key = {issuer.with_suffix(".key")}
database = {index}
crlnumber = {number}
default_md = default
default_crl_days = 1
""")
            command = (self.openssl, "ca", "-config", config, "-batch")
            valid, revoked, stale = (directory / name for name in ("valid", "revoked", "stale"))
            rotation.pilot.run(*command, "-gencrl", "-out", valid)
            rotation.pilot.run(*command, "-gencrl", "-out", stale,
                               "-crl_lastupdate", "200101000000Z", "-crl_nextupdate", "200102000000Z")
            rotation.pilot.run(*command, "-revoke", subject)
            rotation.pilot.run(*command, "-gencrl", "-out", revoked)
            return valid, revoked, stale

        return (*lists(self.old.root, self.old.intermediate),
                *lists(self.old.intermediate, self.old.leaf))

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_python_chain_crls_on_direct_and_ingress(self):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        sdk = rotation.drill.load_sdk(rotation.pilot.ROOT)
        with tempfile.TemporaryDirectory(dir="/tmp") as scratch, ExitStack() as stack:
            home = Path(scratch).resolve()
            root, revoked_ca, stale_ca, issuer, revoked_leaf, stale_leaf = self.crls(home)
            token = os.urandom(32).hex()
            spec = rotation.drill.build_project_spec("chain", token)
            cert, key = rotation.install(home, self.old)
            config = rotation.drill.write_server_config(
                home / "server.json", data_root=rotation.drill.make_private_dir(home / "data"),
                tls_cert=cert, tls_key=key, projects=[spec])
            _, port = rotation.drill.start_server(stack, binary, config, "chain", [])
            front = rotation.drill.make_private_dir(home / "in")
            routes = rotation.start_routes(stack, front, port, self.old.root, [spec])
            _, ingress = rotation.launch_ingress_process(
                stack, binary, front, cert, [spec], routes, tls_key=key)
            bundle = home / "trust.pem"
            marker = os.urandom(16)
            for label, endpoint in (("direct", port), ("ingress", ingress)):
                options = dict(host="127.0.0.1", port=endpoint, server_name="localhost",
                               project="chain", credential="operator", token=token, ca_file=bundle)
                rotation.publish(bundle, rotation.bundle(self.old.root, root, issuer))
                good = sdk.Client(**options, check_server_crl_chain=True)
                good.kv_put("marker", marker)
                with good.open_session() as session:
                    rotation.check_session(session, self.old, marker)
                # Preserve leaf-only compatibility for deployments with one CRL.
                rotation.publish(bundle, rotation.bundle(self.old.root, issuer))
                leaf_only = sdk.Client(**options, check_server_crl=True)
                self.assertEqual(leaf_only.kv_get("marker"), marker)
                # OpenSSL verification codes for revoked, expired and missing CRLs.
                for lists, code in (
                    ((revoked_ca, issuer), 23), ((root, revoked_leaf), 23),
                    ((stale_ca, issuer), 12), ((root, stale_leaf), 12),
                    ((issuer,), 3), ((root,), 3),
                ):
                    with self.subTest(endpoint=label, lists=lists):
                        rotation.publish(bundle, rotation.bundle(self.old.root, *lists))
                        rotation.expect_refusal(sdk, good, code)  # New session reloads trust.
                        for leaf in (False, True):
                            client = sdk.Client(**options, check_server_crl=leaf,
                                                check_server_crl_chain=True)
                            with self.assertRaises(sdk.ConnectError) as caught:
                                client.kv_put("marker", b"must not reach server")
                            cause = caught.exception.__cause__
                            self.assertIsInstance(cause, ssl.SSLCertVerificationError)
                            self.assertEqual(cause.verify_code, code)
                rotation.publish(bundle, rotation.bundle(self.old.root, root, issuer))
                with good.open_session() as session:
                    self.assertEqual(session.kv_get("marker"), marker)

    def der_crls(self, home):
        for path in self.crls(home):
            out = path.with_suffix(".der")
            rotation.pilot.run(self.openssl, "crl", "-in", path, "-outform", "DER", "-out", out)
            yield out

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_shard_activation_requires_current_intermediate_status(self):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        sdk = rotation.drill.load_sdk(rotation.pilot.ROOT)
        with tempfile.TemporaryDirectory(dir="/tmp") as scratch:
            home = Path(scratch).resolve()
            root, _, stale, issuer, _, _ = self.der_crls(home)
            lists = rotation.drill.make_private_dir(home / "server-crl")
            shutil.copyfile(root, lists / "current.der")
            shutil.copyfile(stale, lists / "stale.der")
            worker = (self.old.root, *rotation.install(home, self.old))
            front = (self.new.root, *rotation.install(rotation.drill.make_private_dir(home / "in"), self.new))
            rotation.pilot.probe_layout_crl(binary, sdk, "ML-DSA-65 chain", home, worker, front,
                                            leaf_crl=issuer)

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_ingress_checks_worker_leaf_and_intermediate_crls(self):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        sdk = rotation.drill.load_sdk(rotation.pilot.ROOT)
        with tempfile.TemporaryDirectory(dir="/tmp") as scratch, ExitStack() as stack:
            home = Path(scratch).resolve()

            root, revoked_ca, stale_ca, issuer, revoked_leaf, stale_leaf = self.der_crls(home)
            damaged = home / "bad-signature.der"
            data = root.read_bytes()
            damaged.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
            token, marker = os.urandom(32).hex(), os.urandom(16)
            spec = rotation.drill.build_project_spec(rotation.PROJECT, token)
            cert, key = rotation.install(home, self.old)
            config = rotation.drill.write_server_config(
                home / "server.json", data_root=rotation.drill.make_private_dir(home / "data"),
                tls_cert=cert, tls_key=key, projects=[spec])
            _, port = rotation.drill.start_server(stack, binary, config, "worker", [])
            direct = rotation.drill.make_client(sdk, port=port, project=rotation.PROJECT,
                                                token=token, ca_file=self.old.root)
            direct.kv_put("marker", marker)
            front = rotation.drill.make_private_dir(home / "in")
            cert, key = rotation.install(front, self.new)
            contacts = []
            routes = rotation.start_routes(stack, front, port, self.old.root, [spec],
                                           on_connect=lambda: contacts.append(None))
            for leaf_list, ca_list, accept in (
                (issuer, None, True), (issuer, root, True),
                (issuer, revoked_ca, False), (revoked_leaf, root, False),
                (issuer, stale_ca, False), (stale_leaf, root, False),
                (issuer, damaged, False), (issuer, root, True),
            ):
                with self.subTest(leaf=leaf_list, ca=ca_list), ExitStack() as live:
                    routes[0]["worker_crl"] = str(leaf_list)
                    if ca_list:
                        routes[0]["worker_issuer_crl"] = str(ca_list)
                    _, ingress = rotation.launch_ingress_process(
                        live, binary, front, cert, [spec], routes, tls_key=key)
                    client = rotation.drill.make_client(sdk, port=ingress, project=rotation.PROJECT,
                                                        token=token, ca_file=self.new.root)
                    if accept:
                        self.assertEqual(client.kv_get("marker"), marker)
                    else:
                        rotation.expect_unavailable(sdk, client, contacts, lambda s: s.kv_get("marker"))
                        rotation.expect_unavailable(sdk, client, contacts, lambda s: s.kv_put("marker", b"bad"))
                        self.assertEqual(direct.kv_get("marker"), marker)

            path = front / "ingress.json"
            original = json.loads(path.read_text())
            for leaf_list, ca_list, error in (
                (None, root, "worker_issuer_crl requires worker_crl"),
                (issuer, revoked_leaf, "distinct issuers"),
                (issuer, self.old.root, "invalid worker chain CRL"),
            ):
                with self.subTest(error=error):
                    route = original["projects"][0]
                    if leaf_list:
                        route["worker_crl"] = str(leaf_list)
                    else:
                        del route["worker_crl"]
                    route["worker_issuer_crl"] = str(ca_list)
                    path.write_text(json.dumps(original))
                    result = subprocess.run([binary, "harbor-ingress", path], capture_output=True,
                                            text=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("READY", result.stdout)
                    self.assertIn(error, result.stderr)

    def test_listener_preflight_checks_revocation_at_both_levels(self):
        check = Path(__file__).resolve().parents[1] / "check_listener_tls.py"
        chain = self.root / "crl-chain.pem"
        chain.write_bytes(rotation.bundle(self.old.leaf, self.old.intermediate))
        overlap = self.root / "crl-overlap.pem"
        overlap.write_bytes(rotation.bundle(self.old.root, self.new.root))

        root, revoked_ca, stale, issuer, revoked_leaf, _ = self.crls(self.root)
        combined = self.root / "combined.crl"
        combined.write_bytes(rotation.bundle(root, issuer))
        for paths, error in (
            ([root, issuer], None), ([combined], None),
            ([root, revoked_leaf], "certificate revoked"),
            ([revoked_ca, issuer], "certificate revoked"),
            ([stale, issuer], "CRL has expired"),
            ([issuer], "unable to get certificate CRL"),
            ([root], "unable to get certificate CRL"),
            ([combined, self.new.root], "expected only X509 CRL"),
        ):
            with self.subTest(paths=paths):
                command = [sys.executable, check, "--hostname", "localhost", "--chain", chain,
                           "--key", self.old.key, "--ca", overlap, "--ca", self.old.root]
                for path in paths:
                    command.extend(["--crl", path])
                result = subprocess.run(command, text=True, capture_output=True)
                if error:
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(error, result.stderr)
                    self.assertEqual(result.stdout, "")
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.count("leaf_sha256="), 2)

    def connect(self, presented, trust):
        path = self.root / "presented.pem"
        path.write_bytes(rotation.bundle(*presented))
        context = rotation.pilot.tls_context(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path, self.old.key)
        return rotation.pilot.handshake(context, trust, "localhost")[0]

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_worker_restart_timing_includes_launch_once(self):
        import tls_route_cost as cost

        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        sdk = rotation.drill.load_sdk(rotation.pilot.ROOT)
        for harbor in (False, True):
            with self.subTest(harbor=harbor), tempfile.TemporaryDirectory(dir="/tmp") as tmp:
                trial = cost.trial(binary, self.openssl, sdk, Path(tmp).resolve(),
                                   "economy", harbor, cost.ML, 2, restart=True)
                self.assertEqual(len(trial["samples"]), 2)
                self.assertEqual(len(trial["worker_exchanges"]), 4 if harbor else 0)
                for sample in trial["samples"]:
                    self.assertGreater(sample["start_us"], 0)
                    self.assertLessEqual(sample["start_us"],
                                         sample["wake_get_us" if harbor else "before_connect_us"])
                    self.assertAlmostEqual(sample["total_us"], sample["before_connect_us"]
                                           + sample["connect_us"] + sample["wake_get_us"])

    def test_trust_dates_cover_unused_roots(self):
        check = Path(__file__).resolve().parents[1] / "check_trust_dates.py"
        staged = self.root / "staged.pem"
        for cert, seconds, expected in (
            (self.old.root, 0, ""),
            (self.old.expired_root, 0, "expired or expires too soon"),
            (self.old.root, 365 * 86400, "expired or expires too soon"),
            (self.old.leaf, 0, "missing CA basic constraint"),
        ):
            with self.subTest(cert=cert, seconds=seconds):
                staged.write_bytes(rotation.bundle(self.new.root, cert))
                result = subprocess.run(
                    [sys.executable, "-B", check, "--openssl", self.openssl,
                     "--min-validity-seconds", str(seconds), self.old.root, staged],
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, int(bool(expected)), result.stderr)
                self.assertIn(expected, result.stderr)
                self.assertEqual(result.stdout.count("sha256="), 0 if expected else 3)

    def test_listener_rejects_unused_out_of_date_overlap_anchor(self):
        check = Path(__file__).resolve().parents[1] / "check_listener_tls.py"
        chain = self.root / "listener-chain.pem"
        chain.write_bytes(rotation.bundle(self.old.leaf, self.old.intermediate))
        trust = self.root / "listener-overlap.pem"
        future = self.root / "future.pem"
        issuer = self.new.root.parent
        rotation.pilot.run(self.openssl, "x509", "-req", "-in", issuer / "root.csr",
                           "-signkey", self.new.root.with_suffix(".key"), "-out", future,
                           "-extfile", issuer / "chain.cnf", "-extensions", "ca",
                           "-not_before", "20990101000000Z", "-not_after", "21000101000000Z")
        for pair, reason in (
            ((self.old.root, self.new.expired_root), "expired CA"),
            ((self.new.expired_root, self.old.root), "expired CA"),
            ((self.old.root, future), "not valid yet"),
        ):
            with self.subTest(pair=pair):
                trust.write_bytes(rotation.bundle(*pair))
                # A valid path to old.root masks the other root during verification.
                self.connect((self.old.leaf, self.old.intermediate), trust)
                result = subprocess.run(
                    [sys.executable, "-B", check, "--chain", chain, "--key", self.old.key,
                     "--hostname", "localhost", "--ca", self.old.root, "--ca", trust],
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertIn(str(trust), result.stderr)
                self.assertEqual(result.stdout, "")

    def test_listener_requires_presented_chain_to_match_verified_path(self):
        check = Path(__file__).resolve().parents[1] / "check_listener_tls.py"
        chain = self.root / "staged-path.pem"
        trust = self.root / "cached-issuer.pem"
        trust.write_bytes(rotation.bundle(self.old.root, self.old.intermediate))
        for name, parts, root, ok in (
            ("omitted root", (self.old.intermediate,), self.old.root, True),
            ("included root", (self.old.intermediate, self.old.root), self.old.root, True),
            ("extra", (self.old.intermediate, self.new.root), self.old.root, False),
            ("duplicate", (self.old.intermediate, self.old.intermediate), self.old.root, False),
            ("unordered", (self.old.root, self.old.intermediate), self.old.root, False),
            ("cached issuer", (), trust, False),
        ):
            with self.subTest(name=name):
                presented = (self.old.leaf, *parts)
                # Each path succeeds with ordinary OpenSSL path building.
                self.connect(presented, root)
                chain.write_bytes(rotation.bundle(*presented))
                result = subprocess.run(
                    [sys.executable, "-B", check, "--chain", chain, "--key", self.old.key,
                     "--hostname", "localhost", "--ca", root],
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
                if not ok:
                    self.assertIn("presented chain", result.stderr)
                    self.assertEqual(result.stdout, "")

    def test_staged_files_require_every_client_trust_bundle(self):
        check = Path(__file__).resolve().parents[1] / "check_listener_tls.py"
        cert = self.root / "staged.pem"
        overlap = self.root / "overlap-client.pem"
        overlap.write_bytes(rotation.bundle(self.old.root, self.new.root))
        for name, parts, key, host, ca in (
            ("good", (self.old.intermediate,), self.old.key, "localhost", self.old.root),
            ("incomplete", (), self.old.key, "localhost", self.old.root),
            ("wrong issuer", (self.old.lookalike,), self.old.key, "localhost", self.old.root),
            ("wrong key", (self.old.intermediate,), self.new.key, "localhost", self.old.root),
            ("wrong name", (self.old.intermediate,), self.old.key, "wrong.invalid", self.old.root),
            ("other cohort", (self.old.intermediate,), self.old.key, "localhost", self.new.root),
        ):
            with self.subTest(name):
                data = rotation.bundle(self.old.leaf, *parts)
                cert.write_bytes(data)
                result = subprocess.run(
                    [sys.executable, "-B", check, "--chain", cert, "--key", key,
                     "--hostname", host, "--ca", overlap, "--ca", ca],
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(cert.read_bytes(), data)
                self.assertEqual(result.returncode, 0 if name == "good" else 1, result.stderr)
                if name == "good":
                    self.assertEqual(result.stdout.count("leaf_sha256="), 2)
                else:
                    self.assertIn("TLS preflight failed", result.stderr)

    def test_complete_chain(self):
        client = self.connect((self.old.leaf, self.old.intermediate), self.old.root)
        rotation.pilot.tls_details(client, rotation.SIGALG)
        self.assertEqual(client.get_verified_chain(), self.old.ders())
        self.assertEqual(client.get_unverified_chain(), self.old.ders()[:2])

    def test_broken_paths_have_distinct_errors(self):
        for name, presented, trust, code in (
            ("missing", (self.old.leaf,), self.old.root, rotation.UNKNOWN_ISSUER),
            ("unrelated", (self.old.leaf, self.new.intermediate), self.old.root, rotation.UNKNOWN_ISSUER),
            ("lookalike", (self.old.leaf, self.old.lookalike), self.old.root, rotation.BAD_SIGNATURE),
            ("retired", (self.old.leaf, self.old.intermediate), self.new.root, rotation.UNKNOWN_ISSUER),
            *((name, certs, self.old.root, code) for name, certs, code in rotation.expired_paths(self.old)),
            ("expired root", (self.old.leaf, self.old.intermediate), self.old.expired_root, rotation.EXPIRED),
        ):
            with self.subTest(name), self.assertRaises(ssl.SSLCertVerificationError) as caught:
                self.connect(presented, trust)
            self.assertEqual(caught.exception.verify_code, code)

    def test_expired_issuers_change_only_serial_and_dates(self):
        def identity(cert):
            return rotation.pilot.run(
                self.openssl, "x509", "-in", cert, "-noout", "-subject", "-issuer", "-pubkey", "-ext",
                "basicConstraints,keyUsage,subjectKeyIdentifier,authorityKeyIdentifier")

        for valid, expired in ((self.old.intermediate, self.old.expired_intermediate),
                               (self.old.root, self.old.expired_root)):
            with self.subTest(valid.name):
                self.assertEqual(identity(valid), identity(expired))
                self.assertNotEqual(valid.read_bytes(), expired.read_bytes())

    def test_broken_paths_keeps_its_three_cases(self):
        # The management drill maps exactly these to its own alerts.
        self.assertEqual([code for _, _, code in rotation.broken_paths(self.old, self.new)],
                         [rotation.UNKNOWN_ISSUER, rotation.UNKNOWN_ISSUER, rotation.BAD_SIGNATURE])

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_mismatched_key_is_refused_at_startup(self):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        home = rotation.drill.make_private_dir(self.root / "mismatch")
        cert, key = rotation.install(home, self.old)
        rotation.publish(key, self.new.key.read_bytes())
        config = rotation.drill.write_server_config(
            home / "server.json", data_root=rotation.drill.make_private_dir(home / "data"),
            tls_cert=cert, tls_key=key,
            projects=[rotation.drill.build_project_spec("chain", os.urandom(32).hex())])
        result = subprocess.run([binary, config], capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("READY", result.stdout)

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_unusable_worker_trust_stops_ingress_startup(self):
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        root = self.old.root.read_bytes()
        spec = rotation.drill.build_project_spec("chain", os.urandom(32).hex())
        # A short path keeps the route socket within macOS sockaddr_un.
        with tempfile.TemporaryDirectory(dir="/tmp") as scratch:
            for name, data in (("good", root), ("empty", b""), ("cut", root[:len(root) // 2]),
                               ("expired", self.old.expired_root.read_bytes()),
                               ("overlap", root + self.new.expired_root.read_bytes()),
                               ("reverse", self.new.expired_root.read_bytes() + root),
                               ("half", root + self.new.root.read_bytes()[:-200]), ("missing", None)):
                with self.subTest(name):
                    home = rotation.drill.make_private_dir(Path(scratch).resolve() / name)
                    cert, key = rotation.install(home, self.old)
                    ca = home / "ca.pem"
                    if data is not None:
                        ca.write_bytes(data)
                    route = dict(id="chain", socket=str(home / "chain"), server_name="localhost", ca_file=str(ca))

                    def launch():
                        with rotation.ExitStack() as stack:
                            rotation.launch_ingress_process(stack, binary, home, cert, [spec], [route], tls_key=key)

                    if name == "good":
                        launch()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "exited with status 1"):
                            launch()


if __name__ == "__main__":
    unittest.main()

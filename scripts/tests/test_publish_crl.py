"""Disposable local tests for scripts/publish_crl.py."""

from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
import io
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import publish_crl as tool  # noqa: E402
from scripts.benchmarks import tls_identity_pilot as pilot  # noqa: E402

SCRIPT = ROOT / "scripts" / "publish_crl.py"
CERT_CONFIG = """\
[req]
distinguished_name = dn
[dn]
[ca]
basicConstraints = critical,CA:TRUE,pathlen:1
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
[ca_no_crlsign]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign
subjectKeyIdentifier = hash
[ca_false]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,cRLSign
subjectKeyIdentifier = hash
[intermediate]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
[leaf]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:localhost
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
[client_leaf]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = clientAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"""


def find_openssl() -> str:
    homebrew = Path("/opt/homebrew/bin/openssl")
    found = str(homebrew) if homebrew.exists() else shutil.which("openssl")
    if not found:
        raise unittest.SkipTest("OpenSSL executable not found")
    return found


def has_mldsa65(openssl: str) -> bool:
    output = subprocess.run(
        [openssl, "list", "-signature-algorithms"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return "ML-DSA-65" in output.upper()


def fmt_openssl_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M%SZ")


def run_openssl(openssl: str, *args: object) -> str:
    return subprocess.run(
        [openssl, *(str(a) for a in args)],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    ).stdout.strip()


class DisposableCA:
    """Self-contained local CA fixture for CRL issuance in a temp directory."""

    def __init__(
        self,
        openssl: str,
        directory: Path,
        name: str,
        key_args: tuple[str, ...],
        *,
        ca_ext: str = "ca",
        issuer: DisposableCA | None = None,
    ):
        self.openssl = openssl
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        self.key_args = key_args
        self.cert_cfg = self.dir / "cert.cnf"
        self.cert_cfg.write_text(CERT_CONFIG, encoding="ascii")
        self.cert = self.dir / f"{name}.pem"
        self.key = self.dir / f"{name}.key"
        run_openssl(openssl, "genpkey", *key_args, "-out", self.key)

        if issuer is None:
            csr = self.dir / f"{name}.csr"
            run_openssl(
                openssl, "req", "-new", "-key", self.key, "-out", csr,
                "-config", self.cert_cfg, "-subj", f"/CN={name}",
            )
            run_openssl(
                openssl, "x509", "-req", "-in", csr, "-signkey", self.key,
                "-out", self.cert, "-extfile", self.cert_cfg, "-extensions", ca_ext,
                "-days", "5",
            )
        else:
            csr = self.dir / f"{name}.csr"
            run_openssl(
                openssl, "req", "-new", "-key", self.key, "-out", csr,
                "-config", self.cert_cfg, "-subj", f"/CN={name}",
            )
            run_openssl(
                openssl, "x509", "-req", "-in", csr, "-CA", issuer.cert, "-CAkey", issuer.key,
                "-out", self.cert, "-extfile", self.cert_cfg, "-extensions", ca_ext, "-days", "4",
            )

        self.index = self.dir / "index"
        self.index.touch()
        self.crlnumber = self.dir / "crlnumber"
        self.crlnumber.write_text("01\n", encoding="ascii")
        self.ca_cfg = self.dir / "ca.cnf"
        self.ca_cfg.write_text(
            f"""[ca]
default_ca = fixture
[fixture]
certificate = {self.cert}
private_key = {self.key}
database = {self.index}
crlnumber = {self.crlnumber}
crl_extensions = crl_ext
default_md = default
default_crl_days = 1
[crl_ext]
authorityKeyIdentifier = keyid:always
""",
            encoding="ascii",
        )

    def issue_leaf(self, stem: str, *, ext: str = "leaf") -> tuple[Path, Path]:
        cert = self.dir / f"{stem}.pem"
        key = self.dir / f"{stem}.key"
        csr = self.dir / f"{stem}.csr"
        run_openssl(self.openssl, "genpkey", *self.key_args, "-out", key)
        run_openssl(
            self.openssl, "req", "-new", "-key", key, "-out", csr,
            "-config", self.cert_cfg, "-subj", f"/CN={stem}",
        )
        run_openssl(
            self.openssl, "x509", "-req", "-in", csr, "-CA", self.cert, "-CAkey", self.key,
            "-out", cert, "-extfile", self.cert_cfg, "-extensions", ext, "-days", "2",
        )
        return cert, key

    def revoke(self, cert: Path) -> None:
        run_openssl(self.openssl, "ca", "-config", self.ca_cfg, "-batch", "-revoke", cert)

    def gencrl(
        self,
        stem: str,
        *,
        last_update: datetime | None = None,
        next_update: datetime | None = None,
        crl_number_hex: str | None = None,
        omit_crlnumber: bool = False,
        extra_crl_ext: str = "",
    ) -> tuple[Path, Path]:
        cfg = self.ca_cfg
        if crl_number_hex is not None:
            self.crlnumber.write_text(f"{crl_number_hex}\n", encoding="ascii")
        if omit_crlnumber or extra_crl_ext:
            cfg = self.dir / f"ca-{stem}.cnf"
            number_line = "" if omit_crlnumber else f"crlnumber = {self.crlnumber}\n"
            cfg.write_text(
                f"""[ca]
default_ca = fixture
[fixture]
certificate = {self.cert}
private_key = {self.key}
database = {self.index}
{number_line}crl_extensions = crl_ext
default_md = default
default_crl_days = 1
[crl_ext]
authorityKeyIdentifier = keyid:always
{extra_crl_ext}
""",
                encoding="ascii",
            )
        opts: list[object] = []
        if last_update is not None:
            opts.extend(["-crl_lastupdate", fmt_openssl_time(last_update)])
        if next_update is not None:
            opts.extend(["-crl_nextupdate", fmt_openssl_time(next_update)])
        pem = self.dir / f"{stem}.crl"
        der = self.dir / f"{stem}.der"
        run_openssl(self.openssl, "ca", "-config", cfg, "-batch", "-gencrl", *opts, "-out", pem)
        run_openssl(self.openssl, "crl", "-in", pem, "-outform", "DER", "-out", der)
        return pem, der


class PublishCrlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.openssl = find_openssl()
        cls.mldsa_available = has_mldsa65(cls.openssl)
        cls.hybrid_ok, _ = pilot.drill.check_hybrid_tls_support()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="emda-test-publish-crl-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()

    def _run_lifecycle_for_algorithm(self, label: str, key_args: tuple[str, ...]):
        ca = DisposableCA(self.openssl, self.root / label, f"{label}-ca", key_args)
        sibling_cert, sibling_key = ca.issue_leaf("sibling")
        revoked_cert, revoked_key = ca.issue_leaf("revoked")
        now = datetime.now(timezone.utc).replace(microsecond=0)

        # CRL #1 (pre-revocation), still valid for 24h
        crl1_pem, crl1_der = ca.gencrl(
            "crl1", last_update=now - timedelta(hours=2), next_update=now + timedelta(hours=24)
        )
        ca.revoke(revoked_cert)
        # CRL #2 (post-revocation), valid for 12h
        crl2_pem, crl2_der = ca.gencrl(
            "crl2", last_update=now - timedelta(hours=1), next_update=now + timedelta(hours=12)
        )
        # CRL #3 (expiry renewal issued after CRL #2 expires)
        renewal_now = now + timedelta(hours=13)
        crl3_pem, crl3_der = ca.gencrl(
            "crl3", last_update=renewal_now - timedelta(minutes=5), next_update=renewal_now + timedelta(hours=24)
        )

        for fmt in ("der", "pem", "pem-bundle"):
            with self.subTest(algorithm=label, format=fmt):
                out_dir = self.root / f"{label}-{fmt}"
                out_dir.mkdir()
                target = out_dir / f"live.{fmt}"

                # Refuses missing target without --initial
                with self.assertRaisesRegex(tool.PublishError, "pass --initial"):
                    tool.publish_crl(
                        crl_path=crl1_der, ca_path=ca.cert, target_path=target, fmt=fmt,
                        now=now, openssl=self.openssl,
                    )
                self.assertFalse(target.exists())

                # Initial publish succeeds with default mode 0600
                summary1 = tool.publish_crl(
                    crl_path=crl1_pem, ca_path=ca.cert, target_path=target, fmt=fmt,
                    initial=True, now=now, expect_valid=[sibling_cert, revoked_cert],
                    openssl=self.openssl,
                )
                self.assertEqual(summary1["crl_number"], 1)
                self.assertIsNone(summary1["previous_crl_number"])
                self.assertEqual(summary1["revoked_count"], 0)
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                self.assertEqual([p.name for p in out_dir.iterdir()], [target.name])

                # Refuse --initial when target already exists
                with self.assertRaisesRegex(tool.PublishError, "already exists"):
                    tool.publish_crl(
                        crl_path=crl2_der, ca_path=ca.cert, target_path=target, fmt=fmt,
                        initial=True, now=now, openssl=self.openssl,
                    )

                # Set custom permissions (0640) and verify atomic replacement preserves mode & inode semantics
                target.chmod(0o640)
                before_bytes = target.read_bytes()
                before_ino = target.stat().st_ino
                with target.open("rb") as open_old:
                    summary2 = tool.publish_crl(
                        crl_path=crl2_der,
                        ca_path=ca.cert,
                        target_path=target,
                        fmt=fmt,
                        now=now,
                        expect_valid=[sibling_cert],
                        expect_revoked=[revoked_cert],
                        purpose="sslserver",
                        hostname="localhost",
                        openssl=self.openssl,
                    )
                    self.assertEqual(open_old.read(), before_bytes)
                self.assertEqual(summary2["crl_number"], 2)
                self.assertEqual(summary2["previous_crl_number"], 1)
                self.assertEqual(summary2["revoked_count"], 1)
                self.assertNotEqual(target.stat().st_ino, before_ino)
                self.assertEqual(target.stat().st_mode & 0o777, 0o640)
                self.assertEqual([p.name for p in out_dir.iterdir()], [target.name])

                after_v2 = target.read_bytes()
                if fmt == "der":
                    self.assertEqual(after_v2, crl2_der.read_bytes())
                elif fmt == "pem":
                    self.assertIn(b"-----BEGIN X509 CRL-----", after_v2)
                    self.assertNotIn(b"-----BEGIN CERTIFICATE-----", after_v2)
                else:
                    self.assertIn(b"-----BEGIN CERTIFICATE-----", after_v2)
                    self.assertEqual(after_v2.count(b"-----BEGIN X509 CRL-----"), 1)

                # Anti-rollback: older still-valid pre-revocation CRL (#1) is rejected!
                with self.assertRaisesRegex(tool.PublishError, "stale rollback"):
                    tool.publish_crl(
                        crl_path=crl1_der, ca_path=ca.cert, target_path=target, fmt=fmt,
                        now=now, openssl=self.openssl,
                    )
                self.assertEqual(target.read_bytes(), after_v2)

                # Anti-rollback: same CRL number (#2) is rejected!
                with self.assertRaisesRegex(tool.PublishError, "stale rollback"):
                    tool.publish_crl(
                        crl_path=crl2_pem, ca_path=ca.cert, target_path=target, fmt=fmt,
                        now=now, openssl=self.openssl,
                    )
                self.assertEqual(target.read_bytes(), after_v2)

                # Expiry renewal: target (#2) is now expired at renewal_now, #3 replaces it cleanly
                summary3 = tool.publish_crl(
                    crl_path=crl3_der,
                    ca_path=ca.cert,
                    target_path=target,
                    fmt=fmt,
                    now=renewal_now,
                    expect_valid=[sibling_cert],
                    expect_revoked=[revoked_cert],
                    openssl=self.openssl,
                )
                self.assertEqual(summary3["crl_number"], 3)
                self.assertEqual(summary3["previous_crl_number"], 2)

        # Listener TLS preflight (reuses scripts/check_listener_tls.py + hybrid TLS VERIFY_CRL_CHECK_LEAF)
        if self.hybrid_ok:
            preflight_target = self.root / f"{label}-tls.der"
            summary = tool.publish_crl(
                crl_path=crl2_der,
                ca_path=ca.cert,
                target_path=preflight_target,
                fmt="der",
                initial=True,
                now=now,
                chain_path=sibling_cert,
                key_path=sibling_key,
                hostname="localhost",
                openssl=self.openssl,
                quiet=True,
            )
            self.assertEqual(summary["crl_number"], 2)

            # Revoked server chain must fail hybrid TLS CRL preflight without touching target
            revoked_target = self.root / f"{label}-revoked-tls.der"
            with self.assertRaisesRegex(tool.PublishError, "CRL preflight failed"):
                tool.publish_crl(
                    crl_path=crl2_der,
                    ca_path=ca.cert,
                    target_path=revoked_target,
                    fmt="der",
                    initial=True,
                    now=now,
                    chain_path=revoked_cert,
                    key_path=revoked_key,
                    hostname="localhost",
                    openssl=self.openssl,
                    quiet=True,
                )
            self.assertFalse(revoked_target.exists())

            # Changing both paths after baseline verification must not
            # substitute a different, unrevoked listener for the CRL check.
            chain = self.root / f"{label}-changing.pem"
            key = self.root / f"{label}-changing.key"
            chain.write_bytes(revoked_cert.read_bytes())
            key.write_bytes(revoked_key.read_bytes())
            handshake = pilot.handshake

            def replace_after_handshake(*args, **kwargs):
                result = handshake(*args, **kwargs)
                chain.write_bytes(sibling_cert.read_bytes())
                key.write_bytes(sibling_key.read_bytes())
                return result

            output = io.StringIO()
            with patch.object(pilot, "handshake", replace_after_handshake), redirect_stdout(output):
                with self.assertRaisesRegex(tool.PublishError, "CRL preflight failed"):
                    tool.publish_crl(crl_path=crl2_der, ca_path=ca.cert, target_path=revoked_target,
                                     fmt="der", initial=True, now=now, chain_path=chain,
                                     key_path=key, hostname="localhost", openssl=self.openssl, quiet=False)
            self.assertEqual(chain.read_bytes(), sibling_cert.read_bytes())
            self.assertNotIn("Verified ", output.getvalue())
            self.assertFalse(revoked_target.exists())

            # Wrong hostname or mismatched key fails check_listener_tls preflight
            for bad_name, bad_key in (("wrong.invalid", sibling_key), ("localhost", revoked_key)):
                with self.subTest(algorithm=label, bad_name=bad_name, bad_key=bad_key.name):
                    with self.assertRaisesRegex(tool.PublishError, "listener TLS preflight failed"):
                        tool.publish_crl(
                            crl_path=crl2_der,
                            ca_path=ca.cert,
                            target_path=revoked_target,
                            fmt="der",
                            initial=True,
                            now=now,
                            chain_path=sibling_cert,
                            key_path=bad_key,
                            hostname=bad_name,
                            openssl=self.openssl,
                            quiet=True,
                        )
                    self.assertFalse(revoked_target.exists())

    def test_ecdsa_p256_lifecycle_and_preflight(self):
        self._run_lifecycle_for_algorithm("p256", pilot.P256)

    def test_mldsa65_lifecycle_and_preflight(self):
        if not self.mldsa_available:
            self.skipTest("OpenSSL lacks ML-DSA-65")
        self._run_lifecycle_for_algorithm("mldsa65", pilot.ML_DSA)

    def test_rejects_backdated_lastupdate_and_min_crl_number(self):
        ca = DisposableCA(self.openssl, self.root / "mono", "mono-ca", pilot.P256)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _, crl2_der = ca.gencrl(
            "crl2", crl_number_hex="02",
            last_update=now - timedelta(hours=1), next_update=now + timedelta(hours=24),
        )
        # Higher crlNumber (3) but older lastUpdate than current (#2) -> rejected!
        _, backdated_der = ca.gencrl(
            "crl3-backdated", crl_number_hex="03",
            last_update=now - timedelta(hours=2), next_update=now + timedelta(hours=24),
        )
        target = self.root / "mono.der"

        with self.assertRaisesRegex(tool.PublishError, "--min-crl-number"):
            tool.publish_crl(
                crl_path=crl2_der, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, min_crl_number=5, now=now, openssl=self.openssl,
            )
        self.assertFalse(target.exists())

        tool.publish_crl(
            crl_path=crl2_der, ca_path=ca.cert, target_path=target, fmt="der",
            initial=True, min_crl_number=2, now=now, openssl=self.openssl,
        )
        with self.assertRaisesRegex(tool.PublishError, "precedes current lastUpdate"):
            tool.publish_crl(
                crl_path=backdated_der, ca_path=ca.cert, target_path=target, fmt="der",
                now=now, openssl=self.openssl,
            )
        self.assertEqual(target.read_bytes(), crl2_der.read_bytes())

    def test_rejects_tampered_foreign_and_issuer_switch(self):
        ca_a = DisposableCA(self.openssl, self.root / "ca-a", "ca-a", pilot.P256)
        ca_b = DisposableCA(self.openssl, self.root / "ca-b", "ca-b", pilot.P256)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _, crl_a1 = ca_a.gencrl("a1", last_update=now - timedelta(hours=1), next_update=now + timedelta(hours=24))
        _, crl_b2 = ca_b.gencrl(
            "b2", crl_number_hex="02",
            last_update=now - timedelta(minutes=30), next_update=now + timedelta(hours=24),
        )

        # Tampered signature
        tampered = self.root / "tampered.der"
        raw = bytearray(crl_a1.read_bytes())
        raw[-1] ^= 1
        tampered.write_bytes(raw)
        target = self.root / "sig.der"
        with self.assertRaisesRegex(tool.PublishError, "signature verification failed"):
            tool.publish_crl(
                crl_path=tampered, ca_path=ca_a.cert, target_path=target, fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        # Foreign issuer
        with self.assertRaisesRegex(tool.PublishError, "signature verification failed"):
            tool.publish_crl(
                crl_path=crl_b2, ca_path=ca_a.cert, target_path=target, fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        # Even with an overlap CA bundle containing both A and B, switching existing target A -> B fails!
        overlap = self.root / "overlap.pem"
        overlap.write_bytes(ca_a.cert.read_bytes() + ca_b.cert.read_bytes())
        tool.publish_crl(
            crl_path=crl_a1, ca_path=overlap, target_path=target, fmt="der",
            initial=True, now=now, openssl=self.openssl,
        )
        with self.assertRaisesRegex(tool.PublishError, "issuer mismatch"):
            tool.publish_crl(
                crl_path=crl_b2, ca_path=overlap, target_path=target, fmt="der",
                now=now, openssl=self.openssl,
            )
        self.assertEqual(target.read_bytes(), crl_a1.read_bytes())

    def test_rejects_ca_without_crlsign_non_ca_and_expired_ca(self):
        no_crlsign = DisposableCA(self.openssl, self.root / "no-crlsign", "no-crlsign", pilot.P256, ca_ext="ca_no_crlsign")
        not_ca = DisposableCA(self.openssl, self.root / "not-ca", "not-ca", pilot.P256, ca_ext="ca_false")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _, crl_nocrl = no_crlsign.gencrl("c1", last_update=now - timedelta(hours=1), next_update=now + timedelta(hours=24))
        with self.assertRaisesRegex(tool.PublishError, "lacks Key Usage CRL Sign"):
            tool.publish_crl(
                crl_path=crl_nocrl, ca_path=no_crlsign.cert, target_path=self.root / "out1.der",
                fmt="der", initial=True, now=now, openssl=self.openssl,
            )

        _, crl_notca = not_ca.gencrl("c1", last_update=now - timedelta(hours=1), next_update=now + timedelta(hours=24))
        with self.assertRaisesRegex(tool.PublishError, "lacks Basic Constraints CA:TRUE"):
            tool.publish_crl(
                crl_path=crl_notca, ca_path=not_ca.cert, target_path=self.root / "out2.der",
                fmt="der", initial=True, now=now, openssl=self.openssl,
            )

        # OpenSSL 3.0 x509 lacks -not_before/-not_after. Move the verifier's
        # clock past the five-day CA lifetime while the CRL is still fresh.
        expired_ca = DisposableCA(self.openssl, self.root / "expired-ca", "expired-ca", pilot.P256)
        issued = datetime.now(timezone.utc).replace(microsecond=0)
        _, crl_expca = expired_ca.gencrl("c1", last_update=issued, next_update=issued + timedelta(days=7))
        target = self.root / "out3.der"
        args = dict(crl_path=crl_expca, ca_path=expired_ca.cert, target_path=target,
                    fmt="der", initial=True, openssl=self.openssl)
        tool.publish_crl(**args, now=issued, check_only=True)
        with self.assertRaisesRegex(tool.PublishError, "is not valid at"):
            tool.publish_crl(**args, now=issued + timedelta(days=6))
        self.assertFalse(target.exists())

    def test_rejects_stale_future_missing_number_delta_indirect_and_malformed(self):
        ca = DisposableCA(self.openssl, self.root / "bad", "bad-ca", pilot.P256)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        target = self.root / "bad-target.der"

        # Expired candidate CRL
        _, stale = ca.gencrl("stale", last_update=now - timedelta(days=2), next_update=now - timedelta(seconds=1))
        with self.assertRaisesRegex(tool.PublishError, "stale or expires too soon"):
            tool.publish_crl(
                crl_path=stale, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        # Expiring within --min-validity-seconds
        _, soon = ca.gencrl("soon", last_update=now - timedelta(minutes=5), next_update=now + timedelta(minutes=10))
        with self.assertRaisesRegex(tool.PublishError, "stale or expires too soon"):
            tool.publish_crl(
                crl_path=soon, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, min_validity_seconds=3600, openssl=self.openssl,
            )

        # Future lastUpdate rejected with skew=0, accepted with skew=600
        _, future = ca.gencrl("future", last_update=now + timedelta(minutes=5), next_update=now + timedelta(hours=24))
        with self.assertRaisesRegex(tool.PublishError, "in the future"):
            tool.publish_crl(
                crl_path=future, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )
        tool.publish_crl(
            crl_path=future, ca_path=ca.cert, target_path=target, fmt="der",
            initial=True, now=now, max_clock_skew_seconds=600, check_only=True, openssl=self.openssl,
        )

        # Missing CRL Number extension
        _, no_num = ca.gencrl(
            "nonum", omit_crlnumber=True,
            last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24),
        )
        with self.assertRaisesRegex(tool.PublishError, "CRL Number"):
            tool.publish_crl(
                crl_path=no_num, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        # Delta CRL
        _, delta = ca.gencrl(
            "delta", extra_crl_ext="2.5.29.27 = critical, ASN1:INTEGER:1\n",
            last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24),
        )
        with self.assertRaisesRegex(tool.PublishError, "delta CRL"):
            tool.publish_crl(
                crl_path=delta, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        # Indirect / partial CRL via Issuing Distribution Point
        _, indirect = ca.gencrl(
            "indirect",
            extra_crl_ext="issuingDistributionPoint = critical, @idp\n[idp]\nindirectCRL = TRUE\n",
            last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24),
        )
        with self.assertRaisesRegex(tool.PublishError, "Issuing Distribution Point"):
            tool.publish_crl(
                crl_path=indirect, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        # Trailing garbage in DER, concatenated PEM CRLs, and CA bundle containing a CRL
        good_pem, good_der = ca.gencrl("good", last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24))
        trailing = self.root / "trailing.der"
        trailing.write_bytes(good_der.read_bytes() + b"\x00")
        with self.assertRaisesRegex(tool.PublishError, "trailing or non-canonical"):
            tool.publish_crl(
                crl_path=trailing, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        doubled = self.root / "doubled.crl"
        doubled.write_bytes(good_pem.read_bytes() * 2)
        with self.assertRaisesRegex(tool.PublishError, "exactly one X509 CRL"):
            tool.publish_crl(
                crl_path=doubled, ca_path=ca.cert, target_path=target, fmt="pem",
                initial=True, now=now, openssl=self.openssl,
            )

        mixed_ca = self.root / "mixed-ca.pem"
        mixed_ca.write_bytes(ca.cert.read_bytes() + good_pem.read_bytes())
        with self.assertRaisesRegex(tool.PublishError, "only CERTIFICATE blocks"):
            tool.publish_crl(
                crl_path=good_pem, ca_path=mixed_ca, target_path=target, fmt="pem-bundle",
                initial=True, now=now, openssl=self.openssl,
            )

    def test_rejects_symlink_target_corrupt_target_fifo_and_world_writable_mode(self):
        ca = DisposableCA(self.openssl, self.root / "fs", "fs-ca", pilot.P256)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _, crl1 = ca.gencrl("c1", last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24))

        for mode in (0o602, 0o200, 0o4600):
            target = self.root / "bad-mode.der"
            with self.assertRaises(tool.PublishError):
                tool.publish_crl(
                    crl_path=crl1, ca_path=ca.cert, target_path=target, fmt="der",
                    initial=True, mode=mode, openssl=self.openssl,
                )
            self.assertFalse(target.exists())

        # Oversized DER input (> 1 MiB) rejected before OpenSSL parsing
        oversized = self.root / "oversized.der"
        oversized.write_bytes(b"\x30" * (tool.MAX_DER_CRL_BYTES + 1))
        with self.assertRaisesRegex(tool.PublishError, "DER limit"):
            tool.publish_crl(
                crl_path=oversized, ca_path=ca.cert, target_path=self.root / "big.der", fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        # Symlink target rejected
        real_file = self.root / "real.der"
        real_file.write_bytes(crl1.read_bytes())
        link = self.root / "link.der"
        link.symlink_to(real_file)
        with self.assertRaisesRegex(tool.PublishError, "symlink"):
            tool.publish_crl(
                crl_path=crl1, ca_path=ca.cert, target_path=link, fmt="der",
                now=now, openssl=self.openssl,
            )

        # Corrupt existing target fails closed (never silently resets monotonicity)
        corrupt = self.root / "corrupt.der"
        corrupt.write_bytes(b"not-a-valid-crl")
        with self.assertRaises(tool.PublishError):
            tool.publish_crl(
                crl_path=crl1, ca_path=ca.cert, target_path=corrupt, fmt="der",
                now=now, openssl=self.openssl,
            )
        self.assertEqual(corrupt.read_bytes(), b"not-a-valid-crl")

        # FIFO input fails immediately without hanging
        fifo = self.root / "input.fifo"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(tool.PublishError, "regular file"):
            tool.publish_crl(
                crl_path=fifo, ca_path=ca.cert, target_path=self.root / "fifo-out.der", fmt="der",
                initial=True, now=now, openssl=self.openssl,
            )

        # World-writable mode rejected
        with self.assertRaisesRegex(tool.PublishError, "world-writable"):
            tool.parse_mode("0666")

    def test_sync_failure_before_and_after_rename(self):
        target = self.root / "published.der"
        target.write_bytes(b"original")
        directory = os.open(self.root, os.O_RDONLY)
        try:
            with patch.object(tool.os, "fsync", side_effect=OSError("file sync")):
                with self.assertRaisesRegex(OSError, "file sync"):
                    tool.atomic_write_target(target, b"new", 0o600, directory)
            self.assertEqual(target.read_bytes(), b"original")
            self.assertFalse(list(self.root.glob(".published.der.*.tmp")))
            with patch.object(tool.os, "fsync", side_effect=[None, OSError("dir sync")]):
                with self.assertRaisesRegex(tool.PublishError, "durability unknown"):
                    tool.atomic_write_target(target, b"new", 0o600, directory)
            self.assertEqual(target.read_bytes(), b"new")
        finally:
            os.close(directory)

    def test_leaf_expectation_refusals(self):
        ca = DisposableCA(self.openssl, self.root / "leaf", "leaf-ca", pilot.P256)
        other = DisposableCA(self.openssl, self.root / "other", "other-ca", pilot.P256)
        good_cert, _ = ca.issue_leaf("good")
        revoked_cert, _ = ca.issue_leaf("revoked")
        other_cert, _ = other.issue_leaf("other")
        now = datetime.now(timezone.utc).replace(microsecond=0)

        _, crl_before = ca.gencrl("before", last_update=now - timedelta(hours=1), next_update=now + timedelta(hours=24))
        ca.revoke(revoked_cert)
        _, crl_after = ca.gencrl("after", last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24))

        target = self.root / "leaf.der"
        # Pre-revocation CRL must fail --expect-revoked-cert
        with self.assertRaisesRegex(tool.PublishError, "still accepted"):
            tool.publish_crl(
                crl_path=crl_before, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, expect_revoked=[revoked_cert], openssl=self.openssl,
            )
        # Revoked cert passed to --expect-valid-cert must fail
        with self.assertRaisesRegex(tool.PublishError, "expected-valid certificate failed"):
            tool.publish_crl(
                crl_path=crl_after, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, expect_valid=[revoked_cert], openssl=self.openssl,
            )
        # Foreign-CA cert passed to --expect-revoked-cert must fail baseline check
        with self.assertRaisesRegex(tool.PublishError, "not valid even without CRL"):
            tool.publish_crl(
                crl_path=crl_after, ca_path=ca.cert, target_path=target, fmt="der",
                initial=True, now=now, expect_revoked=[other_cert], openssl=self.openssl,
            )
        self.assertFalse(target.exists())

    def test_revocation_requires_leaf_diagnostic(self):
        cert = self.root / "example.pem"
        cert.write_bytes(b"fixture")
        for diagnostic in (
            b"CN = certificate revoked\nerror 3 at 0 depth lookup: unable to get certificate CRL",
            b"error 23 at 1 depth lookup: certificate revoked",
        ):
            replies = [subprocess.CompletedProcess([], 0, b"", b""),
                       subprocess.CompletedProcess([], 2, b"", diagnostic)]
            with patch.object(tool, "run_openssl", side_effect=replies), self.assertRaisesRegex(
                tool.PublishError, "other than revocation"
            ):
                tool.verify_leaf_expectations(
                    self.openssl, cert, None, cert, datetime.now(timezone.utc),
                    expect_valid=[], expect_revoked=[cert], purpose="sslclient", hostname=None,
                )

    def test_three_level_chain_with_explicit_issuer(self):
        key_args = pilot.ML_DSA if self.mldsa_available else pilot.P256
        root_ca = DisposableCA(self.openssl, self.root / "root", "root-ca", key_args)
        inter_ca = DisposableCA(
            self.openssl, self.root / "inter", "inter-ca", key_args,
            ca_ext="intermediate", issuer=root_ca,
        )
        other_root = DisposableCA(self.openssl, self.root / "other-root", "other-root", key_args)
        client, _ = inter_ca.issue_leaf("healthy", ext="client_leaf")
        good_leaf, good_key = inter_ca.issue_leaf("good")
        revoked_leaf, _ = inter_ca.issue_leaf("revoked")
        inter_ca.revoke(revoked_leaf)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _, crl_der = inter_ca.gencrl("c1", last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24))

        target = self.root / "management.der"
        for check_only in (True, False):
            with self.assertRaisesRegex(tool.PublishError, "direct issuer"):
                tool.publish_crl(
                    crl_path=crl_der, ca_path=root_ca.cert, issuer_path=inter_ca.cert,
                    target_path=target, fmt="der", initial=True, now=now, check_only=check_only,
                    expect_valid=[client], purpose="sslclient", openssl=self.openssl,
                )
            self.assertFalse(target.exists())

        _, parent = root_ca.gencrl("parent", last_update=now - timedelta(minutes=5))
        _, stale = root_ca.gencrl("stale", last_update=now - timedelta(days=2),
                                   next_update=now - timedelta(days=1))
        _, unrelated = other_root.gencrl("foreign", last_update=now - timedelta(minutes=5))
        root_ca.revoke(inter_ca.cert)
        _, revoked_parent = root_ca.gencrl("revoked-parent", last_update=now - timedelta(minutes=5))
        options = dict(crl_path=crl_der, ca_path=root_ca.cert, issuer_path=inter_ca.cert,
                       target_path=target, fmt="der", initial=True, now=now, expect_valid=[client],
                       purpose="sslclient", openssl=self.openssl)
        for bad in (stale, unrelated, revoked_parent, crl_der, target):
            with self.subTest(parent=bad), self.assertRaises(tool.PublishError):
                tool.publish_crl(**options, management_issuer_crl=bad)
            self.assertFalse(target.exists())
        tool.publish_crl(**options, management_issuer_crl=parent, check_only=True)
        self.assertFalse(target.exists())
        tool.publish_crl(**options, management_issuer_crl=parent)
        self.assertEqual(target.read_bytes(), crl_der.read_bytes())

        # Untrusted root fails --issuer chain verification
        with self.assertRaisesRegex(tool.PublishError, "does not chain to --ca"):
            tool.publish_crl(
                crl_path=crl_der, ca_path=other_root.cert, issuer_path=inter_ca.cert,
                target_path=self.root / "inter-bad.pem", fmt="pem-bundle",
                initial=True, now=now, openssl=self.openssl,
            )

        # Valid 3-level chain passes leaf + listener TLS preflight and publishes pem-bundle
        chain_file = self.root / "server-chain.pem"
        chain_file.write_bytes(good_leaf.read_bytes() + inter_ca.cert.read_bytes())
        target = self.root / "inter-bundle.pem"
        extra = dict(chain_path=chain_file, key_path=good_key, hostname="localhost") if self.hybrid_ok else {}
        summary = tool.publish_crl(
            crl_path=crl_der,
            ca_path=root_ca.cert,
            issuer_path=inter_ca.cert,
            target_path=target,
            fmt="pem-bundle",
            initial=True,
            now=now,
            expect_valid=[good_leaf],
            expect_revoked=[revoked_leaf],
            openssl=self.openssl,
            quiet=True,
            **extra,
        )
        self.assertEqual(summary["crl_number"], 1)
        self.assertTrue(target.is_file())

    def test_cli_check_only_json_and_exit_codes(self):
        ca = DisposableCA(self.openssl, self.root / "cli", "cli-ca", pilot.P256)
        good_cert, _ = ca.issue_leaf("good")
        revoked_cert, _ = ca.issue_leaf("revoked")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _, crl1 = ca.gencrl("c1", last_update=now - timedelta(hours=1), next_update=now + timedelta(hours=24))
        ca.revoke(revoked_cert)
        _, crl2 = ca.gencrl("c2", last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24))
        target = self.root / "cli.der"

        # --check-only --json validates without creating target
        res = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT),
                "--crl", str(crl1), "--ca", str(ca.cert), "--target", str(target),
                "--format", "der", "--initial", "--check-only", "--json",
                "--now", str(int(now.timestamp())), "--openssl", self.openssl,
            ],
            capture_output=True, text=True, timeout=15, check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(target.exists())
        payload = json.loads(res.stdout)
        self.assertEqual(payload["action"], "check_only")
        self.assertEqual(payload["crl_number"], 1)

        # Real initial publish, then update to #2, then rollback to #1 exits 1
        for crl_file, extra_flags, expected_rc in (
            (crl1, ["--initial"], 0),
            (crl2, ["--expect-valid-cert", str(good_cert), "--expect-revoked-cert", str(revoked_cert)], 0),
            (crl1, [], 1),
        ):
            r = subprocess.run(
                [
                    sys.executable, "-B", str(SCRIPT),
                    "--crl", str(crl_file), "--ca", str(ca.cert), "--target", str(target),
                    "--format", "der", "--now", str(int(now.timestamp())), "--openssl", self.openssl,
                    *extra_flags,
                ],
                capture_output=True, text=True, timeout=15, check=False,
            )
            self.assertEqual(r.returncode, expected_rc, r.stderr)
        self.assertEqual(target.read_bytes(), crl2.read_bytes())

    @unittest.skipUnless("EMDA_SERVER" in os.environ, "EMDA_SERVER is not set")
    def test_live_management_gateway_crl_reload_and_rollback_refusal(self):
        if not self.hybrid_ok:
            self.skipTest("Python lacks hybrid TLS support")
        binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
        home = pilot.drill.make_private_dir(self.root / "gateway-live")
        server_ca = DisposableCA(self.openssl, home / "server-ca", "server-ca", pilot.P256)
        client_ca = DisposableCA(self.openssl, home / "client-ca", "client-ca", pilot.P256)
        srv_cert, srv_key = server_ca.issue_leaf("server", ext="leaf")
        cli_a_cert, cli_a_key = client_ca.issue_leaf("client-a", ext="client_leaf")
        cli_b_cert, cli_b_key = client_ca.issue_leaf("client-b", ext="client_leaf")
        now = datetime.now(timezone.utc).replace(microsecond=0)

        _, crl1 = client_ca.gencrl("c1", last_update=now - timedelta(hours=1), next_update=now + timedelta(hours=24))
        client_ca.revoke(cli_b_cert)
        _, crl2 = client_ca.gencrl("c2", last_update=now - timedelta(minutes=5), next_update=now + timedelta(hours=24))

        live_crl = home / "client.der"
        tool.publish_crl(
            crl_path=crl1, ca_path=client_ca.cert, target_path=live_crl, fmt="der",
            initial=True, now=now, expect_valid=[cli_a_cert, cli_b_cert],
            purpose="sslclient", openssl=self.openssl,
        )

        policy, accounts, grants, gateway = (
            home / name for name in ("policy.json", "accounts.json", "grants.json", "gateway.json")
        )
        spec = pilot.drill.build_project_spec("alpha", os.urandom(32).hex())
        del spec["credentials"]
        server_cfg = pilot.drill.write_server_config(
            home / "server.json", data_root=pilot.drill.make_private_dir(home / "data"),
            tls_cert=srv_cert, tls_key=srv_key, projects=[spec],
        )
        for path, obj in (
            (server_cfg, dict(json.loads(server_cfg.read_text()), credentials_file=str(policy))),
            (policy, {"projects": [{"id": "alpha", "credentials": []}]}),
            (accounts, {"accounts": []}),
            (grants, {"alpha": "manage_read"}),
            (gateway, dict(
                bind="127.0.0.1:0", tls_cert=str(srv_cert), tls_key=str(srv_key),
                client_ca=str(client_ca.cert), client_crl=str(live_crl),
                max_connections=8, timeout_ms=5000,
            )),
        ):
            path.write_text(json.dumps(obj), encoding="utf-8")
            path.chmod(0o600)

        token = pilot.run(binary, "key-accounts", server_cfg, accounts, "issue", "operator", "4102444800", grants)

        def call_gateway(port: int, peer: tuple[Path, Path], *, expect_alert: bool = False):
            ctx = pilot.tls_context(ssl.PROTOCOL_TLS_CLIENT)
            ctx.load_verify_locations(cafile=server_ca.cert)
            ctx.load_cert_chain(*peer)
            body = json.dumps(dict(account="operator", token=token, project="alpha", operation={"op": "list"})).encode()
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                with ctx.wrap_socket(sock, server_hostname="localhost") as stream:
                    if expect_alert:
                        stream.recv(1)
                        raise AssertionError("expected TLS revocation alert")
                    stream.sendall(len(body).to_bytes(4, "big") + body)
                    with stream.makefile("rb") as incoming:
                        size = int.from_bytes(incoming.read(4), "big")
                        return json.loads(incoming.read(size))

        with ExitStack() as stack:
            proc = subprocess.Popen(
                [binary, "key-api-tls", server_cfg, accounts, policy, gateway],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, umask=0o077,
            )
            stack.callback(pilot.drill.stop_server, proc, "management")
            port = pilot.drill.wait_ready_port(proc)

            self.assertEqual(call_gateway(port, (cli_a_cert, cli_a_key)), {"ok": True, "result": []})
            self.assertEqual(call_gateway(port, (cli_b_cert, cli_b_key)), {"ok": True, "result": []})

            tool.publish_crl(
                crl_path=crl2, ca_path=client_ca.cert, target_path=live_crl, fmt="der",
                now=now, expect_valid=[cli_a_cert], expect_revoked=[cli_b_cert],
                purpose="sslclient", openssl=self.openssl,
            )
            pilot.reload_gateway(proc, success=True)

            self.assertEqual(call_gateway(port, (cli_a_cert, cli_a_key)), {"ok": True, "result": []})
            pilot.reject_client(
                lambda: call_gateway(port, (cli_b_cert, cli_b_key), expect_alert=True),
                "TLS_ALERT_CERTIFICATE_REVOKED",
            )

            # Attempting to roll back to crl1 via publish_crl fails and leaves revoked client blocked
            with self.assertRaisesRegex(tool.PublishError, "stale rollback"):
                tool.publish_crl(
                    crl_path=crl1, ca_path=client_ca.cert, target_path=live_crl, fmt="der",
                    now=now, openssl=self.openssl,
                )
            pilot.reject_client(
                lambda: call_gateway(port, (cli_b_cert, cli_b_key), expect_alert=True),
                "TLS_ALERT_CERTIFICATE_REVOKED",
            )

            # A single intermediate CRL covers the leaf but leaves the
            # intermediate's status unknown to the management verifier.
            issuer = DisposableCA(self.openssl, home / "sub", "sub", pilot.P256,
                                  ca_ext="intermediate", issuer=client_ca)
            leaf, key = issuer.issue_leaf("healthy", ext="client_leaf")
            chain = home / "healthy-chain.pem"
            chain.write_bytes(leaf.read_bytes() + issuer.cert.read_bytes())
            _, sub_crl = issuer.gencrl("sub", last_update=now - timedelta(minutes=5),
                                       next_update=now + timedelta(hours=24))
            # Bypass the publisher in this disposable gateway to test its verifier.
            live_crl.write_bytes(sub_crl.read_bytes())
            pilot.reload_gateway(proc, success=True)
            pilot.reject_client(
                lambda: call_gateway(port, (chain, key), expect_alert=True),
                "TLSV1_ALERT_UNKNOWN_CA",
            )
            live_crl.write_bytes(crl2.read_bytes())
            pilot.reload_gateway(proc, success=True)
            self.assertEqual(call_gateway(port, (cli_a_cert, cli_a_key)), {"ok": True, "result": []})


if __name__ == "__main__":
    unittest.main()

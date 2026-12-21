"""Offline and local nonprivileged tests for systemd_project_isolation.sh.

Runs without root, sudo, systemd, or cgroups. When a local emda-server binary
(via EMDA_SERVER or the repository target/ directory) and TLS 1.3 tooling are
available, also exercises the embedded CONFIG and CLIENT scripts live against
two unprivileged emda-server --single-project instances across ordinary and
economy profiles, including strict hybrid TLS negotiation and classical-only
refusal.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import ssl
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("systemd_project_isolation.sh")
SOURCE = SCRIPT.read_text(encoding="utf-8")
REPO = SCRIPT.resolve().parents[2]


def heredoc(tag):
    found, = re.findall(rf"<<'{tag}'\n(.*?)^{tag}$", SOURCE, re.M | re.S)
    return found


def load_heredoc_module(tag):
    namespace = {"__name__": f"systemd_isolation_{tag.lower()}"}
    exec(compile(heredoc(tag), tag, "exec"), namespace)
    return namespace


def functions(*names):
    blocks = []
    for name in names:
        found, = re.findall(rf"^{name}\(\) \{{\n.*?^\}}\n", SOURCE, re.M | re.S)
        blocks.append(found)
    return "".join(blocks)


def bash(program, **env):
    merged_env = dict(os.environ)
    merged_env.update(env)
    return subprocess.run(
        ["bash", "-c", "set -Eeuo pipefail\n" + program],
        capture_output=True,
        text=True,
        timeout=30,
        env=merged_env,
    )


def run_heredoc(tag, *args, env=None):
    return subprocess.run(
        [sys.executable, "-I", "-", *map(str, args)],
        input=heredoc(tag),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        env=env,
    )


def find_local_emda_server():
    candidates = []
    if os.environ.get("EMDA_SERVER"):
        candidates.append(Path(os.environ["EMDA_SERVER"]))
    candidates.extend([
        REPO / "target/debug/emda-server",
        REPO / "target/release/emda-server",
        REPO / "target/aarch64-apple-darwin/release/emda-server",
        REPO / "target/x86_64-apple-darwin/release/emda-server",
    ])
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    return None


def find_hybrid_openssl():
    candidates = []
    if os.environ.get("OPENSSL"):
        candidates.append(os.environ["OPENSSL"])
    if shutil.which("openssl"):
        candidates.append(shutil.which("openssl"))
    for extra in (
        "/opt/homebrew/opt/openssl/bin/openssl",
        "/opt/homebrew/opt/openssl@3.5/bin/openssl",
        "/usr/local/opt/openssl/bin/openssl",
    ):
        if Path(extra).is_file() and os.access(extra, os.X_OK):
            candidates.append(extra)
    seen = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        probe = subprocess.run(
            [candidate, "list", "-kem-algorithms"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if probe.returncode == 0 and "ML-KEM-768" in probe.stdout:
            return candidate
    return None


def find_any_openssl():
    return find_hybrid_openssl() or shutil.which("openssl")


def assert_no_secrets_logged(testcase, text, rotated_token_sha256=None):
    testcase.assertNotIn("01" * 32, text)
    testcase.assertNotIn("02" * 32, text)
    testcase.assertNotIn("PRIVATE KEY", text)
    if rotated_token_sha256:
        for candidate in set(re.findall(r"\b[0-9a-f]{64}\b", text)):
            digest = hashlib.sha256(bytes.fromhex(candidate)).hexdigest()
            testcase.assertNotEqual(
                digest,
                rotated_token_sha256,
                "rotated credential token was leaked in script output",
            )


class Scratch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)


class SyntaxAndCliTest(Scratch):
    def test_shell_and_embedded_python_parse(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
        for tag in ("DIGEST", "CONFIG", "CLIENT"):
            compile(heredoc(tag), tag, "exec")

    def test_parse_args_preserves_default_compatible_invocation(self):
        result = bash(
            functions("usage", "parse_args")
            + 'parse_args /tmp/emda-server\n'
            + 'printf "%s|%s|%s\\n" "$strict_hybrid_tls" "$profile" "$binary_arg"\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "false|ordinary|/tmp/emda-server")

    def test_parse_args_accepts_strict_and_profile_options_in_any_order(self):
        cases = (
            ("--strict-hybrid-tls /tmp/bin", "true|ordinary|/tmp/bin"),
            ("/tmp/bin --strict-hybrid-tls", "true|ordinary|/tmp/bin"),
            ("--strict-hybrid-tls --profile both /tmp/bin", "true|both|/tmp/bin"),
            ("--profile=economy --strict-hybrid-tls /tmp/bin", "true|economy|/tmp/bin"),
            ("--profile ordinary -- /tmp/bin", "false|ordinary|/tmp/bin"),
        )
        for args, expected in cases:
            with self.subTest(args=args):
                result = bash(
                    functions("usage", "parse_args")
                    + f'parse_args {args}\n'
                    + 'printf "%s|%s|%s\\n" "$strict_hybrid_tls" "$profile" "$binary_arg"\n'
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)

    def test_parse_args_rejects_invalid_invocations(self):
        cases = (
            ("", "pass the Linux emda-server binary"),
            ("--unknown /tmp/bin", "Unknown option: --unknown"),
            ("--profile", "Missing value for --profile"),
            ("--profile invalid /tmp/bin", "Unsupported profile: invalid"),
            ("/tmp/a /tmp/b", "Unexpected extra argument: /tmp/b"),
        )
        for args, expected_error in cases:
            with self.subTest(args=args):
                result = bash(functions("usage", "parse_args") + f"parse_args {args}\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected_error, result.stderr)

    def test_resolve_profiles(self):
        for profile, expected in (
            ("ordinary", ["ordinary"]),
            ("economy", ["economy"]),
            ("both", ["ordinary", "economy"]),
        ):
            with self.subTest(profile=profile):
                result = bash(functions("resolve_profiles") + f'resolve_profiles "{profile}"\n')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), expected)

    def test_help_exits_zero_without_sudo(self):
        result = subprocess.run(
            ["bash", str(SCRIPT), "--help"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--strict-hybrid-tls", result.stdout)
        self.assertIn("--profile", result.stdout)


class DigestAndCleanupTest(Scratch):
    def test_binary_sha256_matches_hashlib_and_python_fallback(self):
        sample = self.root / "fake-emda-server"
        sample.write_bytes(b"emda-server-digest-fixture\n" * 17)
        expected = hashlib.sha256(sample.read_bytes()).hexdigest()

        normal = bash(
            functions("binary_sha256")
            + f'python3_bin={sys.executable}\n'
            + f'binary_sha256 "{sample}"\n'
        )
        self.assertEqual(normal.returncode, 0, normal.stderr)
        self.assertEqual(normal.stdout.strip(), expected)

        fallback = bash(
            functions("binary_sha256")
            + f'python3_bin={sys.executable}\n'
            + 'command() { if [[ "$1" == "-v" && ("$2" == "sha256sum" || "$2" == "shasum") ]]; then return 1; fi; builtin command "$@"; }\n'
            + f'binary_sha256 "{sample}"\n'
        )
        self.assertEqual(fallback.returncode, 0, fallback.stderr)
        self.assertEqual(fallback.stdout.strip(), expected)

    def test_cleanup_is_idempotent_and_noop_when_empty(self):
        log = self.root / "sudo.log"
        log.write_text("")
        result = bash(
            functions("cleanup")
            + """
alpha_unit='emda-isolation-abcd@alpha-abcd.service'
beta_unit='emda-isolation-abcd@beta-abcd.service'
unit_file='/run/systemd/system/emda-isolation-abcd@.service'
live_mount='/run/emda-isolation-abcd-live'
scratch='/opt/emda-isolation.abcd'
sudo() {
    shift
    echo "$*" >>"$LOG"
    return 0
}
cleanup
cleanup
""",
            LOG=str(log),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            log.read_text().splitlines(),
            [
                "systemctl stop emda-isolation-abcd@alpha-abcd.service emda-isolation-abcd@beta-abcd.service",
                "systemctl clean --what=state emda-isolation-abcd@alpha-abcd.service emda-isolation-abcd@beta-abcd.service",
                "rm -f /run/systemd/system/emda-isolation-abcd@.service",
                "systemctl daemon-reload",
                "test -d /run/emda-isolation-abcd-live",
                "rmdir -- /run/emda-isolation-abcd-live",
                "rm -rf -- /opt/emda-isolation.abcd",
            ],
        )

        empty_log = self.root / "empty.log"
        empty_log.write_text("")
        noop = bash(
            functions("cleanup")
            + """
alpha_unit='' beta_unit='' unit_file='' live_mount='' scratch=''
sudo() { shift; echo "$*" >>"$LOG"; }
cleanup
""",
            LOG=str(empty_log),
        )
        self.assertEqual(noop.returncode, 0, noop.stderr)
        self.assertEqual(empty_log.read_text(), "")


class ConfigGenerationTest(Scratch):
    def test_ordinary_and_economy_configs_and_permissions(self):
        for profile, strict_flag, expected_hybrid, expected_economy in (
            ("ordinary", "false", False, None),
            ("ordinary", "true", True, None),
            ("economy", "false", False, 16 * 1024 * 1024),
            ("economy", "true", True, 16 * 1024 * 1024),
        ):
            with self.subTest(profile=profile, strict=strict_flag):
                case_root = self.root / f"{profile}-{strict_flag}"
                for project in ("alpha-test", "beta-test"):
                    (case_root / project / "live").mkdir(parents=True)
                    result = run_heredoc(
                        "CONFIG",
                        case_root,
                        project,
                        "/run/emda-test-live",
                        profile,
                        strict_flag,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)

                alpha_cfg_path = case_root / "alpha-test/server.json"
                alpha_auth_path = case_root / "alpha-test/live/credentials.json"
                beta_auth_path = case_root / "beta-test/live/credentials.json"

                self.assertEqual(stat.S_IMODE(alpha_cfg_path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(alpha_auth_path.stat().st_mode), 0o644)

                config = json.loads(alpha_cfg_path.read_text())
                self.assertEqual(config["require_hybrid_kex"], expected_hybrid)
                self.assertEqual(config["credentials_file"], "/run/emda-test-live/credentials.json")
                project_spec, = config["projects"]
                self.assertEqual(project_spec["data_log_bytes"], 8192)
                self.assertEqual(project_spec["sql_log_bytes"], 8192)
                if expected_economy is None:
                    self.assertNotIn("economy_data_bytes", project_spec)
                else:
                    self.assertEqual(project_spec["economy_data_bytes"], expected_economy)

                alpha_auth_text = alpha_auth_path.read_text()
                beta_auth_text = beta_auth_path.read_text()
                self.assertNotIn("01" * 32, alpha_auth_text)
                self.assertNotIn("02" * 32, beta_auth_text)
                alpha_digest = json.loads(alpha_auth_text)["projects"][0]["credentials"][0]["token_sha256"]
                beta_digest = json.loads(beta_auth_text)["projects"][0]["credentials"][0]["token_sha256"]
                self.assertEqual(alpha_digest, hashlib.sha256(bytes([1]) * 32).hexdigest())
                self.assertEqual(beta_digest, hashlib.sha256(bytes([2]) * 32).hexdigest())

    def test_config_rejects_invalid_profile_or_strict_flag(self):
        (self.root / "alpha-x/live").mkdir(parents=True)
        for profile, strict_flag in (("unknown", "false"), ("ordinary", "yes")):
            with self.subTest(profile=profile, strict=strict_flag):
                result = run_heredoc("CONFIG", self.root, "alpha-x", "/run/live", profile, strict_flag)
                self.assertNotEqual(result.returncode, 0)


class StrictTlsParserTest(unittest.TestCase):
    def setUp(self):
        self.client = load_heredoc_module("CLIENT")

    def test_parse_openssl_s_client_brief_accepts_valid_hybrid_output(self):
        sample = "\n".join([
            "CONNECTION ESTABLISHED",
            "Protocol version: TLSv1.3",
            "Ciphersuite: TLS_AES_256_GCM_SHA384",
            "Peer certificate: CN=localhost",
            "Verification: OK",
            "Verified peername: localhost",
            "Negotiated TLS1.3 group: X25519MLKEM768",
            "DONE",
        ])
        self.assertEqual(
            self.client["parse_openssl_s_client_brief"](sample),
            ("TLSv1.3", "X25519MLKEM768", "TLS_AES_256_GCM_SHA384"),
        )

    def test_parse_openssl_s_client_brief_rejects_missing_or_bad_fields(self):
        valid = [
            "CONNECTION ESTABLISHED",
            "Protocol version: TLSv1.3",
            "Ciphersuite: TLS_AES_256_GCM_SHA384",
            "Verification: OK",
            "Verified peername: localhost",
            "Negotiated TLS1.3 group: X25519MLKEM768",
        ]
        for drop in ("CONNECTION ESTABLISHED", "Negotiated TLS1.3 group: X25519MLKEM768", "Verification: OK"):
            with self.subTest(drop=drop):
                broken = "\n".join(line for line in valid if line != drop)
                with self.assertRaises(AssertionError):
                    self.client["parse_openssl_s_client_brief"](broken)
        bad_peer = "\n".join(valid).replace("localhost", "wrong.example")
        with self.assertRaises(AssertionError):
            self.client["parse_openssl_s_client_brief"](bad_peer)

    def test_assert_openssl_handshake_refused_requires_server_alert(self):
        for output in (
            "error:0A000410:SSL routines:ssl3_read_bytes:sslv3 alert handshake failure:SSL alert number 40",
            "error:0A000410:SSL routines:ssl3_read_bytes:tls alert handshake failure:SSL alert number 40",
        ):
            with self.subTest(output=output):
                self.assertEqual(
                    self.client["assert_openssl_handshake_refused"](1, output, "classical-only"),
                    "TLS_ALERT_HANDSHAKE_FAILURE",
                )

        for rc, output in (
            (0, "CONNECTION ESTABLISHED\nNegotiated TLS1.3 group: X25519"),
            (1, "CONNECTION ESTABLISHED\nsslv3 alert handshake failure"),
            (1, "connect: Connection refused"),
            (1, "s_client: Unknown option: -groups"),
            (1, "Error setting groups list"),
        ):
            with self.subTest(rc=rc, output=output):
                with self.assertRaises(AssertionError):
                    self.client["assert_openssl_handshake_refused"](rc, output, "classical-only")

    def test_verify_strict_tls_openssl_rejects_wrong_negotiated_group_or_accepted_classical(self):
        classical_ok = subprocess.CompletedProcess(
            [],
            0,
            stdout="",
            stderr="\n".join([
                "CONNECTION ESTABLISHED",
                "Protocol version: TLSv1.3",
                "Ciphersuite: TLS_AES_256_GCM_SHA384",
                "Verification: OK",
                "Verified peername: localhost",
                "Negotiated TLS1.3 group: X25519",
                "DONE",
            ]),
        )
        with patch.object(self.client["subprocess"], "run", return_value=classical_ok):
            with self.assertRaisesRegex(AssertionError, "unexpected negotiated TLS parameters"):
                self.client["verify_strict_tls_openssl"](4433, "/tmp/cert.pem", "openssl")

        hybrid_ok = subprocess.CompletedProcess(
            [],
            0,
            stdout="",
            stderr=classical_ok.stderr.replace("X25519", "X25519MLKEM768"),
        )
        with patch.object(self.client["subprocess"], "run", side_effect=[hybrid_ok, classical_ok]):
            with self.assertRaisesRegex(AssertionError, "unexpectedly accepted classical-only"):
                self.client["verify_strict_tls_openssl"](4433, "/tmp/cert.pem", "openssl")


LOCAL_SERVER = find_local_emda_server()
LOCAL_OPENSSL = find_any_openssl()
HYBRID_OPENSSL = find_hybrid_openssl()


@unittest.skipUnless(
    LOCAL_SERVER and LOCAL_OPENSSL and ssl.HAS_TLSv1_3,
    "needs a local emda-server binary, openssl, and Python with TLS 1.3",
)
class LiveLocalServerTest(Scratch):
    """Exercises CONFIG and CLIENT against real local unprivileged emda-server instances."""

    def start_pair(self, profile, strict_hybrid_tls):
        scratch = self.root / f"run-{profile}-{strict_hybrid_tls}"
        scratch.mkdir(mode=0o700)
        shutil.copy2(LOCAL_SERVER, scratch / "emda-server")
        (scratch / "emda-server").chmod(0o755)
        alpha, beta = "alpha-local", "beta-local"
        procs = {}
        ports = {}
        strict_flag = "true" if strict_hybrid_tls else "false"
        for project in (alpha, beta):
            project_dir = scratch / project
            live_dir = project_dir / "live"
            work_dir = scratch / f"work-{project}"
            (work_dir / "stores").mkdir(parents=True, mode=0o700)
            project_dir.mkdir(mode=0o700)
            live_dir.mkdir(mode=0o755)
            subprocess.run(
                [
                    LOCAL_OPENSSL,
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=localhost",
                    "-addext",
                    "subjectAltName=DNS:localhost",
                    "-keyout",
                    str(project_dir / "tls-key.pem"),
                    "-out",
                    str(project_dir / "tls-cert.pem"),
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            cfg_res = run_heredoc("CONFIG", scratch, project, live_dir, profile, strict_flag)
            self.assertEqual(cfg_res.returncode, 0, cfg_res.stderr)
            proc = subprocess.Popen(
                [str(scratch / "emda-server"), "--single-project", str(project_dir / "server.json")],
                cwd=str(work_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                umask=0o077,
            )
            self.addCleanup(self._stop_process, proc)
            ready = select.select([proc.stdout], [], [], 15)[0]
            self.assertTrue(ready, f"{project} failed to become READY within 15 seconds")
            line = proc.stdout.readline().strip()
            self.assertTrue(line.startswith("READY 127.0.0.1:"), f"unexpected startup line: {line!r}")
            procs[project] = proc
            ports[project] = line.rsplit(":", 1)[1]

        # Stub systemctl reload -> SIGHUP to the real local alpha emda-server process.
        fake_bin = scratch / "bin"
        fake_bin.mkdir(mode=0o700)
        systemctl = fake_bin / "systemctl"
        systemctl.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "reload" ] && [ "$2" = "emda-local@alpha-local.service" ]; then\n'
            f"    exec kill -HUP {procs[alpha].pid}\n"
            "fi\n"
            'echo "unexpected systemctl args: $*" >&2\n'
            "exit 1\n"
        )
        systemctl.chmod(0o700)
        return scratch, alpha, ports[alpha], beta, ports[beta], fake_bin

    @staticmethod
    def _stop_process(proc):
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

    def test_default_compatible_mode_runs_against_real_server(self):
        scratch, alpha, alpha_port, beta, beta_port, fake_bin = self.start_pair("ordinary", False)
        env = dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}")
        result = run_heredoc(
            "CLIENT",
            scratch,
            alpha,
            alpha_port,
            beta,
            beta_port,
            "emda-local@alpha-local.service",
            "ordinary",
            "false",
            LOCAL_OPENSSL,
            env=env,
        )
        self.assertEqual(result.returncode, 0, f"stdout={result.stdout}\nstderr={result.stderr}")
        self.assertIn("Isolated systemd workers reported CPU time and resident memory (profile=ordinary", result.stdout)
        self.assertNotIn("TLS proof", result.stdout)
        rotated_sha = json.loads((scratch / alpha / "live/credentials.json").read_text())["projects"][0]["credentials"][0]["token_sha256"]
        assert_no_secrets_logged(self, result.stdout + "\n" + result.stderr, rotated_sha)

    def test_strict_hybrid_tls_both_profiles_and_both_verifiers(self):
        client_mod = load_heredoc_module("CLIENT")
        has_python_hybrid = client_mod["python_supports_strict_tls"]()
        if not has_python_hybrid and not HYBRID_OPENSSL:
            self.skipTest("needs Python 3.15+ or OpenSSL 3.5+ with X25519MLKEM768")

        openssl_for_test = HYBRID_OPENSSL or LOCAL_OPENSSL
        for profile in ("ordinary", "economy"):
            with self.subTest(profile=profile):
                scratch, alpha, alpha_port, beta, beta_port, fake_bin = self.start_pair(profile, True)
                # Exercise the full CLIENT script end-to-end when this Python can connect over hybrid TLS.
                if has_python_hybrid:
                    env = dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}")
                    result = run_heredoc(
                        "CLIENT",
                        scratch,
                        alpha,
                        alpha_port,
                        beta,
                        beta_port,
                        "emda-local@alpha-local.service",
                        profile,
                        "true",
                        openssl_for_test,
                        env=env,
                    )
                    self.assertEqual(result.returncode, 0, f"stdout={result.stdout}\nstderr={result.stderr}")
                    for role in ("alpha", "beta"):
                        self.assertIn(
                            f"TLS proof (profile={profile} project={role}): "
                            "protocol=TLSv1.3 group=X25519MLKEM768 suite=TLS_AES_256_GCM_SHA384",
                            result.stdout,
                        )
                        self.assertIn(
                            f"TLS refusal (profile={profile} project={role} case=classical-only): "
                            "rejected reason=TLS_ALERT_HANDSHAKE_FAILURE",
                            result.stdout,
                        )
                        self.assertIn(
                            f"TLS refusal (profile={profile} project={role} case=aes128-only): "
                            "rejected reason=TLS_ALERT_HANDSHAKE_FAILURE",
                            result.stdout,
                        )
                    self.assertIn(f"(profile={profile} alpha_rss_bytes=", result.stdout)
                    rotated_sha = json.loads((scratch / alpha / "live/credentials.json").read_text())["projects"][0]["credentials"][0]["token_sha256"]
                    assert_no_secrets_logged(self, result.stdout + "\n" + result.stderr, rotated_sha)

                # Also explicitly verify the openssl s_client verifier path against the real server
                # (this is the path used on Ubuntu ARM64 when system python3 is < 3.15).
                if HYBRID_OPENSSL:
                    for project, port in ((alpha, alpha_port), (beta, beta_port)):
                        proof = client_mod["verify_strict_tls_openssl"](
                            port,
                            scratch / project / "tls-cert.pem",
                            HYBRID_OPENSSL,
                        )
                        self.assertEqual(proof["protocol"], "TLSv1.3")
                        self.assertEqual(proof["group"].upper(), "X25519MLKEM768")
                        self.assertEqual(proof["suite"], "TLS_AES_256_GCM_SHA384")
                        self.assertEqual(
                            proof["refusals"],
                            {
                                "classical-only": "TLS_ALERT_HANDSHAKE_FAILURE",
                                "aes128-only": "TLS_ALERT_HANDSHAKE_FAILURE",
                            },
                        )
                        self.assertEqual(proof["verifier"], "openssl-s_client")

    def test_strict_verifiers_fail_against_non_strict_server(self):
        client_mod = load_heredoc_module("CLIENT")
        has_python_hybrid = client_mod["python_supports_strict_tls"]()
        if not has_python_hybrid and not HYBRID_OPENSSL:
            self.skipTest("needs Python 3.15+ or OpenSSL 3.5+ with X25519MLKEM768")

        scratch, alpha, alpha_port, _, _, _ = self.start_pair("ordinary", False)
        cafile = scratch / alpha / "tls-cert.pem"
        if has_python_hybrid:
            with self.assertRaisesRegex(AssertionError, "unexpectedly accepted classical-only"):
                client_mod["verify_strict_tls_python"](alpha_port, cafile)
        if HYBRID_OPENSSL:
            with self.assertRaisesRegex(AssertionError, "unexpectedly accepted classical-only"):
                client_mod["verify_strict_tls_openssl"](alpha_port, cafile, HYBRID_OPENSSL)


if __name__ == "__main__":
    unittest.main()

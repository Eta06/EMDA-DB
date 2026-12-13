#!/usr/bin/env python3.15
"""Rotate ML-DSA-65 root -> intermediate -> leaf chains on live loopback listeners.

Run with Homebrew Python 3.15 and EMDA_SERVER set to an existing build. The
same sequence runs against a direct server, then the client-facing identity of
a real Harbor ingress. All keys and data are disposable. Any unexpected
outcome, including missing ML-DSA-65 support, fails the run.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import selectors
import signal
import ssl
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tls_identity_pilot as pilot  # noqa: E402
from sdk_upgrade_matrix import launch_ingress_process, start_routes  # noqa: E402

drill = pilot.drill
SIGALG = "mldsa65"
PROJECT = "chain"
# OpenSSL X509_V_ERR_CERT_SIGNATURE_FAILURE and UNABLE_TO_GET_ISSUER_CERT_LOCALLY.
BAD_SIGNATURE, UNKNOWN_ISSUER = 7, 20
CHAIN_CONFIG = pilot.CERT_CONFIG.replace("pathlen:0", "pathlen:1") + """\
[intermediate]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = {skid}
authorityKeyIdentifier = keyid:always
"""


@dataclass(frozen=True)
class Chain:
    root: Path
    intermediate: Path
    leaf: Path
    key: Path
    lookalike: Path  # Same issuer, subject and key identifier, but another key.

    def ders(self):
        return [ssl.PEM_cert_to_DER_cert(path.read_text(encoding="ascii"))
                for path in (self.leaf, self.intermediate, self.root)]


def bundle(*paths):
    return b"".join(path.read_bytes() for path in paths)


def issue_chain(openssl, directory, name):
    drill.make_private_dir(directory)
    config = directory / "chain.cnf"
    config.write_text(CHAIN_CONFIG.format(skid="hash"), encoding="ascii")
    root, root_key = pilot.issue_root(openssl, config, directory / f"{name}-root", pilot.ML_DSA)

    def issue(stem, subject, section, issuer, issuer_key, settings=config):
        cert, key, csr = (directory / f"{stem}.{kind}" for kind in ("pem", "key", "csr"))
        pilot.run(openssl, "genpkey", *pilot.ML_DSA, "-out", key)
        pilot.run(openssl, "req", "-new", "-key", key, "-out", csr, "-config", settings,
                  "-subj", f"/CN={subject}")
        pilot.run(openssl, "x509", "-req", "-in", csr, "-CA", issuer, "-CAkey", issuer_key,
                  "-out", cert, "-extfile", settings, "-extensions", section, "-days", "1")
        return cert, key

    subject = f"Chain rotation {name} intermediate"
    intermediate, intermediate_key = issue("intermediate", subject, "intermediate", root, root_key)
    leaf, key = issue("leaf", f"Chain rotation {name} leaf", "leaf", intermediate, intermediate_key)
    # Copying the identifier makes OpenSSL select this issuer and fail the
    # signature itself, rather than stopping at an identifier mismatch.
    skid = pilot.run(openssl, "x509", "-in", intermediate, "-noout", "-ext",
                     "subjectKeyIdentifier").splitlines()[-1].strip()
    copied = directory / "lookalike.cnf"
    copied.write_text(CHAIN_CONFIG.format(skid=skid), encoding="ascii")
    lookalike, _ = issue("lookalike", subject, "intermediate", root, root_key, copied)

    for cert in (root, intermediate, leaf, lookalike):
        text = pilot.run(openssl, "x509", "-in", cert, "-noout", "-text")
        if (text.count("Signature Algorithm: ML-DSA-65") != 2
                or text.count("Public Key Algorithm: ML-DSA-65") != 1):
            raise RuntimeError(f"{cert.name} is not entirely ML-DSA-65")
    pilot.run(openssl, "verify", "-x509_strict", "-check_ss_sig", "-CAfile", root,
              "-no-CApath", "-no-CAstore", "-untrusted", intermediate,
              "-purpose", "sslserver", "-verify_hostname", "localhost", leaf)
    return Chain(root, intermediate, leaf, key, lookalike)


def publish(path, data):
    stage = path.with_name(path.name + ".new")
    stage.write_bytes(data)
    stage.chmod(0o600)
    stage.replace(path)


class Listener:
    """A live process and the paths it was started with."""

    def __init__(self, label, proc, port, cert, key):
        self.label, self.proc, self.port, self.cert, self.key = label, proc, port, cert, key
        self.pending = b""

    def reload(self, *, success, timeout=5):
        self.proc.send_signal(signal.SIGHUP)
        self.await_reload(success=success, timeout=timeout)

    def await_reload(self, *, success, timeout=5):
        # Ingress also logs policy reloads here. Read the descriptor itself:
        # select cannot see lines already held in the TextIOWrapper's buffer.
        good = b"emda-server listener TLS configuration reloaded"
        bad = b"emda-server listener TLS reload failed, keeping previous configuration"
        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            selector.register(self.proc.stderr, selectors.EVENT_READ)
            while True:
                while b"\n" in self.pending:
                    line, self.pending = self.pending.split(b"\n", 1)
                    if line in (good, bad):
                        if (line == good) is not success:
                            raise RuntimeError(f"{self.label} unexpected reload outcome: {line.decode()}")
                        return
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise RuntimeError(f"{self.label} did not acknowledge the TLS reload")
                data = os.read(self.proc.stderr.fileno(), 65536)
                if not data:
                    raise RuntimeError(f"{self.label} exited during the TLS reload")
                self.pending += data


def check_session(session, chain, marker):
    details = pilot.tls_details(session._stream, SIGALG)
    expected = chain.ders()
    if session._stream.get_unverified_chain() != expected[:2]:
        raise RuntimeError("Listener presented an unexpected certificate chain")
    if session._stream.get_verified_chain() != expected:
        raise RuntimeError("Client verified an unexpected certificate chain")
    if session.kv_get("marker") != marker:
        raise RuntimeError("Authenticated readback mismatch")
    return details


def expect_refusal(sdk, client, code):
    try:
        with client.open_session():
            pass
    except sdk.ConnectError as error:
        cause = error.__cause__
        if not isinstance(cause, ssl.SSLCertVerificationError) or cause.verify_code != code:
            raise
    else:
        raise RuntimeError(f"Client accepted the listener, expected verification error {code}")


def rotate(sdk, listener, token, old, new, trust):
    """Every accept and refusal below opens a new TLS connection."""
    label = listener.label
    marker = os.urandom(16)

    def client(name):
        return drill.make_client(sdk, port=listener.port, project=PROJECT, token=token,
                                 ca_file=trust[name])

    def accept(name, chain):
        with client(name).open_session() as session:
            return check_session(session, chain, marker)

    def refuse(name, code=UNKNOWN_ISSUER):
        expect_refusal(sdk, client(name), code)

    client("old").kv_put("marker", marker)
    details = accept("old", old)
    accept("overlap", old)
    refuse("new")
    pilot.reject_downgrade(f"{label} old chain", listener.port, trust["old"])
    print(f"PASSED {label} old chain: {details}; old and overlap trust read, new-only trust refused ({UNKNOWN_ISSUER})")

    # The listener cannot judge a client's trust path, so these reloads succeed.
    # The key still matches the leaf and only the peer can detect the fault.
    for case, presented, code in (
        ("missing intermediate", (old.leaf,), UNKNOWN_ISSUER),
        ("unrelated intermediate", (old.leaf, new.intermediate), UNKNOWN_ISSUER),
        ("lookalike intermediate", (old.leaf, old.lookalike), BAD_SIGNATURE),
    ):
        publish(listener.cert, bundle(*presented))
        listener.reload(success=True)
        for name in ("old", "overlap"):
            refuse(name, code)
        publish(listener.cert, bundle(old.leaf, old.intermediate))
        listener.reload(success=True)
        accept("old", old)
        print(f"REJECTED {label} {case} (expected): {code}; server reload accepted it, repaired chain reads")

    publish(listener.cert, bundle(new.leaf, new.intermediate))
    listener.reload(success=False)
    accept("old", old)
    accept("overlap", old)
    refuse("new")
    pilot.reject_downgrade(f"{label} retained chain", listener.port, trust["old"])
    print(f"PASSED {label} mismatched key reload failed, old chain retained")

    with client("overlap").open_session() as existing:
        check_session(existing, old, marker)
        publish(listener.key, new.key.read_bytes())
        listener.reload(success=True)
        details = accept("overlap", new)
        check_session(existing, old, marker)
    print(f"PASSED {label} rotated: {details}; overlap trust read, open session kept its old identity")

    accept("new", new)
    refuse("old")
    pilot.reject_downgrade(f"{label} new chain", listener.port, trust["new"])
    print(f"PASSED {label} retirement: new-only trust read, retired root refused ({UNKNOWN_ISSUER})")
    if listener.proc.poll() is not None:
        raise RuntimeError(f"{label} exited during rotation")


def install(root, chain):
    cert, key = root / "live.pem", root / "live.key"
    publish(cert, bundle(chain.leaf, chain.intermediate))
    publish(key, chain.key.read_bytes())
    return cert, key


def probe(binary, sdk, openssl, root):
    old, new, worker = (issue_chain(openssl, root / name, name) for name in ("old", "new", "worker"))
    print("PASSED ML-DSA-65 root -> intermediate -> leaf: 3 hierarchies, OpenSSL strict verification")
    trust = {"old": old.root, "new": new.root, "overlap": root / "overlap.pem"}
    publish(trust["overlap"], bundle(old.root, new.root))

    def serve(stack, name, chain, spec):
        home = drill.make_private_dir(root / name)
        cert, key = install(home, chain)
        config = drill.write_server_config(
            home / "server.json", data_root=drill.make_private_dir(home / "data"),
            tls_cert=cert, tls_key=key, projects=[spec],
        )
        proc, port = drill.start_server(stack, binary, config, name, [])
        return proc, port, cert, key

    token = os.urandom(32).hex()
    with ExitStack() as stack:
        spec = drill.build_project_spec(PROJECT, token)
        rotate(sdk, Listener("direct", *serve(stack, "direct", old, spec)), token, old, new, trust)

    token = os.urandom(32).hex()
    with ExitStack() as stack:
        spec = drill.build_project_spec(PROJECT, token, economy_bytes=32 << 20)
        _, port, _, _ = serve(stack, "upstream", worker, spec)
        # Ingress verifies its worker against a separate, unrotated hierarchy.
        home = drill.make_private_dir(root / "in")
        cert, key = install(home, old)
        routes = start_routes(stack, home, port, worker.root, [spec])
        proc, port = launch_ingress_process(stack, binary, home, cert, [spec], routes, tls_key=key)
        rotate(sdk, Listener("Harbor ingress", proc, port, cert, key), token, old, new, trust)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openssl", type=Path, default=Path("/opt/homebrew/bin/openssl"),
                        help="path to an OpenSSL executable with ML-DSA-65")
    args = parser.parse_args()
    openssl = args.openssl.resolve(strict=True)
    supported, note = drill.check_hybrid_tls_support()
    if not supported:
        raise RuntimeError(f"UNAVAILABLE Python hybrid TLS control: {note}")
    binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
    print(f"Python {sys.version.split()[0]} / {ssl.OPENSSL_VERSION}")
    print(f"{openssl}: {pilot.run(openssl, 'version')}")
    print(f"{binary}: {pilot.run(binary, '--version')}")
    with binary.open("rb") as source:
        print(f"server_sha256={hashlib.file_digest(source, 'sha256').hexdigest()}")
    # A short path keeps the Harbor route socket within macOS sockaddr_un.
    with tempfile.TemporaryDirectory(prefix="emda-chain-", dir="/tmp") as scratch:
        probe(binary, drill.load_sdk(pilot.ROOT), openssl, Path(scratch).resolve())
    print("PASSED direct and Harbor ingress chain rotation")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"ERROR {error}: {error.stderr.strip()}")

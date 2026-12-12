#!/usr/bin/env python3.15
"""Probe ECDSA P-256 and ML-DSA-65 server identities with local TLS only.

Run with Homebrew Python 3.15 and EMDA_SERVER set to an existing build.
The probe exits 0 when controls pass and the ML-DSA outcome is accounted for,
including an explicit rejection or unavailable capability. Use --require-ml-dsa
to require both the OpenSSL control and real SDK/server exchange to succeed.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts import upgrade_drill as drill  # noqa: E402


CERT_CONFIG = """\
[req]
distinguished_name = dn
[dn]
[ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
[leaf]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:localhost
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"""
P256 = ("-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
ML_DSA = ("-algorithm", "ML-DSA-65")
UNSUPPORTED_SIGNATURE = 76  # OpenSSL X509_V_ERR_UNSUPPORTED_SIGNATURE_ALGORITHM.
TLS_REJECTIONS = {
    "NO_SHARED_SIGNATURE_ALGORITHMS",
    "NO_SUITABLE_SIGNATURE_ALGORITHM",
    "SSLV3_ALERT_HANDSHAKE_FAILURE",
}


def run(*args):
    return subprocess.run(
        args, check=True, capture_output=True, text=True, timeout=15, umask=0o077
    ).stdout.strip()


def issue_root(openssl, config, path, key_args):
    cert, key = path.with_suffix(".pem"), path.with_suffix(".key")
    run(openssl, "genpkey", *key_args, "-out", key)
    run(
        openssl, "req", "-new", "-x509", "-key", key, "-out", cert,
        "-config", config, "-extensions", "ca", "-days", "2",
        "-subj", f"/CN=TLS identity pilot {path.name}",
    )
    return cert, key


def issue_identity(openssl, config, directory, key_args):
    ca, ca_key = issue_root(openssl, config, directory / "root", key_args)
    csr, cert, key = (directory / name for name in ("leaf.csr", "leaf.pem", "leaf.key"))
    run(openssl, "genpkey", *key_args, "-out", key)
    run(
        openssl, "req", "-new", "-key", key, "-out", csr, "-config", config,
        "-subj", "/CN=TLS identity pilot leaf",
    )
    def sign(output, *validity):
        run(
            openssl, "x509", "-req", "-in", csr, "-CA", ca, "-CAkey", ca_key,
            "-out", output, "-extfile", config, "-extensions", "leaf", *validity,
        )

    sign(cert, "-days", "1")
    sign(directory / "expired.pem", "-not_before", "200101000000Z",
         "-not_after", "200102000000Z")
    run(
        openssl, "verify", "-x509_strict", "-check_ss_sig", "-CAfile", ca,
        "-no-CApath", "-no-CAstore", "-purpose", "sslserver", "-verify_hostname", "localhost", cert,
    )
    return ca, cert, key


def tls_context(protocol):
    context = ssl.SSLContext(protocol)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.set_groups(drill.REQUIRED_TLS_GROUP)
    context.set_ciphersuites(drill.REQUIRED_TLS_CIPHER)
    return context


def handshake(server_context, ca, hostname):
    client_context = tls_context(ssl.PROTOCOL_TLS_CLIENT)
    client_context.hostname_checks_common_name = False
    client_context.load_verify_locations(cafile=ca)
    client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    client = client_context.wrap_bio(client_in, client_out, server_hostname=hostname)
    server = server_context.wrap_bio(server_in, server_out, server_side=True)
    peers = ((client, client_out, server_in), (server, server_out, client_in))
    done, sent = [False, False], [0, 0]
    for _ in range(16):
        for i, (peer, outgoing, incoming) in enumerate(peers):
            if not done[i]:
                try:
                    peer.do_handshake()
                    done[i] = True
                except ssl.SSLWantReadError:
                    pass
            flight = outgoing.read()
            sent[i] += incoming.write(flight)
        if all(done):
            return client, server, sent
    raise RuntimeError("Memory BIO handshake did not complete")


def tls_details(peer, expected_sigalg):
    version, group, cipher = peer.version(), peer.group(), peer.cipher()[0]
    sigalg = peer.server_sigalg()
    details = f"{version} {group} {cipher}, server_sigalg={sigalg}"
    if (version, (group or "").upper(), cipher, sigalg) != (
        "TLSv1.3", drill.REQUIRED_TLS_GROUP, drill.REQUIRED_TLS_CIPHER, expected_sigalg
    ):
        raise RuntimeError(f"Unexpected negotiated TLS parameters: {details}")
    return details


def probe_memory(label, identity, wrong_ca, sigalg, experimental):
    ca, cert, key = identity
    server = tls_context(ssl.PROTOCOL_TLS_SERVER)
    server.num_tickets = 0
    try:
        server.load_cert_chain(cert, key)
    except ssl.SSLError as error:
        if not experimental or error.reason not in {"UNSUPPORTED_ALGORITHM", "UNKNOWN_CERTIFICATE_TYPE"}:
            raise
        print(f"UNAVAILABLE {label} memory BIO certificate load: {error}")
        return
    try:
        client, peer, (c2s, s2c) = handshake(server, ca, "localhost")
    except ssl.SSLCertVerificationError as error:
        if not experimental or error.verify_code != UNSUPPORTED_SIGNATURE:
            raise
        print(f"REJECTED {label} memory BIO certificate verification: {error}")
        return
    except ssl.SSLError as error:
        if not experimental or error.reason not in TLS_REJECTIONS:
            raise
        print(f"REJECTED {label} memory BIO handshake: {error}")
        return
    details = tls_details(client, sigalg)
    tls_details(peer, sigalg)
    expected_chain = [ssl.PEM_cert_to_DER_cert(path.read_text(encoding="ascii")) for path in (cert, ca)]
    if client.get_verified_chain() != expected_chain:
        raise RuntimeError(f"{label} verified an unexpected certificate chain")
    print(f"PASSED {label} memory BIO: {details}, client_to_server={c2s} B, server_to_client={s2c} B")

    check_refusals(f"{label} memory BIO", ca, wrong_ca,
                   lambda trust, name: handshake(server, trust, name))
    return True


def check_refusals(label, ca, wrong_ca, connect):
    for case, trust, name, code in (
        ("wrong root", wrong_ca, "localhost", 20),
        ("wrong name", ca, "wrong-name.invalid", 62),
    ):
        try:
            connect(trust, name)
        except ssl.SSLCertVerificationError as error:
            if error.verify_code != code:
                raise
            print(f"REJECTED {label} {case} (expected): {code} {error.verify_message}")
        else:
            raise RuntimeError(f"{label} accepted {case}")


def probe_server(binary, sdk, label, directory, identity, wrong_ca, sigalg, experimental, clients):
    ca, cert, key = identity
    token = os.urandom(32).hex()
    project = "tls-identity-pilot"
    config = drill.write_server_config(
        directory / "server.json", data_root=drill.make_private_dir(directory / "data"),
        tls_cert=cert, tls_key=key, projects=[drill.build_project_spec(project, token)],
    )
    started = False
    try:
        with ExitStack() as stack:
            _, port = drill.start_server(stack, binary, config, label, [])
            started = True
            print(f"PASSED {label} emda-server startup: READY 127.0.0.1:{port}")
            client = drill.make_client(sdk, port=port, project=project, token=token, ca_file=ca)
            try:
                session = client.open_session()
            except sdk.ConnectError as error:
                cause = error.__cause__
                if not experimental or not isinstance(cause, ssl.SSLError) or not (
                    cause.reason in TLS_REJECTIONS
                    or isinstance(cause, ssl.SSLCertVerificationError)
                    and cause.verify_code == UNSUPPORTED_SIGNATURE
                ):
                    raise
                print(f"REJECTED {label} Python SDK handshake: {cause}")
                return
            with session:
                details = tls_details(session._stream, sigalg)
                status = session.project_status()
                if status["storage"] != "open":
                    raise RuntimeError(f"{label} SDK project_status did not report open storage")
            print(f"PASSED {label} Python SDK handshake: {details}, authenticated project_status=open")

            def connect(trust, name):
                peer = sdk.Client(
                    host="127.0.0.1", port=port, server_name=name, project=project,
                    credential="operator", token=token, ca_file=str(trust), timeout=5,
                )
                try:
                    with peer.open_session():
                        pass
                except sdk.ConnectError as error:
                    if isinstance(error.__cause__, ssl.SSLCertVerificationError):
                        raise error.__cause__
                    raise

            check_refusals(f"{label} Python SDK", ca, wrong_ca, connect)
            for name, command in clients:
                check_client(name, command, port, project, token, ca, label, wrong_ca)
            return True
    except RuntimeError as error:
        # The drill's cleanup reports a nonzero exit over the readiness error.
        startup = error.__context__
        if not experimental or started or str(error) != f"Server {label!r} exited with status 1" or not (
            isinstance(startup, RuntimeError)
            and str(startup).startswith("Unexpected emda-server startup line: ''; stderr=")
            and "failed to parse private key as RSA, ECDSA, or EdDSA" in str(startup)
        ):
            raise
        print(f"REJECTED {label} emda-server startup (status 1): {startup}")
        print(f"UNAVAILABLE {label} Python SDK handshake: server did not reach READY")


def check_expiry(binary, sdk, label, directory, identity, clients):
    ca, _, key = identity
    token = os.urandom(32).hex()
    project = "expired-leaf"
    config = drill.write_server_config(
        directory / "expired.json", data_root=drill.make_private_dir(directory / "expired-data"),
        tls_cert=directory / "expired.pem", tls_key=key,
        projects=[drill.build_project_spec(project, token)],
    )
    with ExitStack() as stack:
        _, port = drill.start_server(stack, binary, config, label, [])
        client = drill.make_client(sdk, port=port, project=project, token=token, ca_file=ca)
        try:
            with client.open_session():
                raise RuntimeError(f"{label} SDK accepted expired leaf")
        except sdk.ConnectError as error:
            cause = error.__cause__
            if not isinstance(cause, ssl.SSLCertVerificationError) or cause.verify_code != 10:
                raise
            print(f"REJECTED {label} Python SDK expired leaf (expected): 10")
        for name, command in clients:
            check_client(name, command, port, project, token, ca, label, expired=True)


def check_client(name, command, port, project, token, ca, label, wrong_ca=None, expired=False):
    sys.stdout.flush()
    result = subprocess.run(
        command,
        input=json.dumps(dict(port=port, project=project, token=token, expired=expired,
                              ca=str(ca), wrongCa=str(wrong_ca), label=label)),
        text=True, timeout=25,
    )
    if result.returncode:
        raise RuntimeError(f"{label} {name} probe failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--openssl", type=Path, default=Path("/opt/homebrew/opt/openssl/bin/openssl"),
        help="path to the Homebrew OpenSSL executable",
    )
    parser.add_argument("--require-ml-dsa", action="store_true",
                        help="fail on unavailable or rejected ML-DSA-65")
    parser.add_argument("--node", help="also require this Node executable to pass SDK checks")
    parser.add_argument("--rust-client", type=Path, help="path to the tls_identity_client example")
    args = parser.parse_args()
    clients = []
    if args.node:
        clients.append(("Node SDK", [args.node, Path(__file__).with_name("tls_identity_node.mjs")]))
    if args.rust_client:
        clients.append(("Rust client", [args.rust_client.resolve(strict=True)]))
    openssl = args.openssl.resolve(strict=True)
    version = run(openssl, "version")
    if not version.startswith("OpenSSL "):
        raise RuntimeError(f"Expected OpenSSL at {openssl}, got {version}")
    supported, note = drill.check_hybrid_tls_support()
    if not supported:
        raise RuntimeError(f"UNAVAILABLE Python hybrid TLS control: {note}")
    binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
    print(f"Python {sys.version.split()[0]} / {ssl.OPENSSL_VERSION}")
    print(f"{openssl}: {version}")
    print(f"{binary}: {run(binary, '--version')}")
    with binary.open("rb") as source:
        print(f"server_sha256={hashlib.file_digest(source, 'sha256').hexdigest()}")
    algorithms = run(openssl, "list", "-signature-algorithms")
    sdk = drill.load_sdk(ROOT)

    ml_dsa_passed = False
    with tempfile.TemporaryDirectory(prefix="emda-tls-identity-") as scratch:
        directory = Path(scratch).resolve()
        config = directory / "cert.cnf"
        config.write_text(CERT_CONFIG, encoding="utf-8")
        wrong_ca, _ = issue_root(openssl, config, directory / "unrelated", P256)
        for label, key_args, sigalg in (
            ("ECDSA P-256", P256, "ecdsa_secp256r1_sha256"),
            ("ML-DSA-65", ML_DSA, "mldsa65"),
        ):
            experimental = key_args == ML_DSA
            if experimental and not re.search(r"\bML-DSA-65\b", algorithms, re.IGNORECASE):
                print(f"UNAVAILABLE {label} identity: OpenSSL signature algorithm list omits ML-DSA-65")
                continue
            case_dir = drill.make_private_dir(directory / ("ml-dsa" if experimental else "ecdsa"))
            identity = issue_identity(openssl, config, case_dir, key_args)
            print(f"PASSED {label} certificate chain: OpenSSL strict server verification for localhost")
            memory_ok = probe_memory(label, identity, wrong_ca, sigalg, experimental)
            server_ok = probe_server(binary, sdk, label, case_dir, identity, wrong_ca, sigalg, experimental, clients)
            if server_ok:
                check_expiry(binary, sdk, label, case_dir, identity, clients)
            if experimental:
                ml_dsa_passed = memory_ok and server_ok
    if args.require_ml_dsa and not ml_dsa_passed:
        sys.exit("ERROR ML-DSA-65 did not pass both probes")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"ERROR {error}: {error.stderr.strip()}")

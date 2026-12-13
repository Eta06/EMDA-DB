#!/usr/bin/env python3.15
"""Probe local ECDSA P-256 and ML-DSA-65 identities directly and optionally via Harbor.

Run with Homebrew Python 3.15 and EMDA_SERVER set to an existing build.
The probe exits 0 when controls pass and the ML-DSA outcome is accounted for,
including an explicit rejection or unavailable capability. Use --require-ml-dsa
to require both the OpenSSL control and real SDK/server exchange to succeed.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(ROOT / "scripts"))
import upgrade_drill as drill  # noqa: E402
from sdk_upgrade_matrix import launch_ingress, start_ingress, start_routes  # noqa: E402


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


def alert_reason(error):
    # OpenSSL 3.5 uses SSLV3 names for these TLS 1.3 alerts. Preserve
    # the precise alert and never accept an unrelated handshake error.
    return {
        "SSLV3_ALERT_HANDSHAKE_FAILURE": "TLS_ALERT_HANDSHAKE_FAILURE",
        "SSLV3_ALERT_CERTIFICATE_REVOKED": "TLS_ALERT_CERTIFICATE_REVOKED",
        "SSLV3_ALERT_CERTIFICATE_EXPIRED": "TLS_ALERT_CERTIFICATE_EXPIRED",
    }.get(error.reason, error.reason)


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


def issue_identity(openssl, config, directory, key_args, *, client=False):
    ca, ca_key = issue_root(openssl, config, directory / f"{directory.name}-root", key_args)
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
        "-no-CApath", "-no-CAstore", "-purpose", "sslclient" if client else "sslserver",
        *(() if client else ("-verify_hostname", "localhost")), cert,
    )
    return ca, cert, key


def tls_context(protocol):
    context = ssl.SSLContext(protocol)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.set_groups(drill.REQUIRED_TLS_GROUP)
    context.set_ciphersuites(drill.REQUIRED_TLS_CIPHER)
    return context


def handshake(server_context, ca, hostname, *, chain_crls=None):
    client_context = tls_context(ssl.PROTOCOL_TLS_CLIENT)
    client_context.hostname_checks_common_name = False
    client_context.load_verify_locations(cafile=ca)
    if chain_crls is not None:
        client_context.load_verify_locations(cafile=chain_crls)
        client_context.verify_flags |= ssl.VERIFY_CRL_CHECK_CHAIN
    return handshake_contexts(server_context, client_context, hostname)


def handshake_contexts(server_context, client_context, hostname):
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

            reject_downgrade(f"{label} direct", port, ca)
            check_peers(sdk, port, project, token, ca, wrong_ca, label, clients)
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
        check_expired_peers(sdk, port, project, token, ca, label, clients)


def check_peers(sdk, port, project, token, ca, wrong_ca, label, clients):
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


def check_expired_peers(sdk, port, project, token, ca, label, clients):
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


def restricted_context(protocol, classical):
    context = tls_context(protocol)
    if classical:
        context.set_groups("X25519")
    else:
        context.set_ciphersuites("TLS_AES_128_GCM_SHA256")
    return context


def reject_downgrade(label, port, ca):
    for classical, case in ((True, "classical only"), (False, "AES-128 only")):
        client = restricted_context(ssl.PROTOCOL_TLS_CLIENT, classical)
        client.load_verify_locations(cafile=ca)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            try:
                with client.wrap_socket(sock, server_hostname="localhost"):
                    raise RuntimeError(f"{label} accepted {case}")
            except ssl.SSLError as error:
                if alert_reason(error) != "TLS_ALERT_HANDSHAKE_FAILURE":
                    raise
                print(f"REJECTED {label} {case} (expected): {error.reason}")


def restricted_worker(identity, exercise):
    # Observe the worker side too. An unavailable response alone could
    # mean a broken route, a mismatched name or a TCP connection failure.
    ca, cert, key = identity

    def accept(listener, context):
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(5)
            with context.wrap_socket(connection, server_side=True):
                raise RuntimeError("Harbor negotiated a restricted worker connection")

    for classical, case, expected in (
        (True, "classical only", "NO_SUITABLE_KEY_SHARE"),
        (False, "AES-128 only", "NO_SHARED_CIPHER"),
    ):
        ctx = restricted_context(ssl.PROTOCOL_TLS_SERVER, classical)
        ctx.load_cert_chain(cert, key)
        with socket.create_server(("127.0.0.1", 0)) as listener, ThreadPoolExecutor(1) as pool:
            listener.settimeout(10)
            result = pool.submit(accept, listener, ctx)
            exercise(listener.getsockname()[1], case, ca, "localhost")
            try:
                result.result()
            except ssl.SSLError as error:
                if error.reason != expected:
                    raise
                print(f"REJECTED worker-side {case} (expected): {error.reason}")
            else:
                raise RuntimeError("Missing worker TLS refusal")


def probe_harbor(binary, sdk, label, directory, identity, frontend, sigalg, clients, worker_crl):
    """Keep the two issuers distinct and change one worker trust input per trial."""
    ca, cert, key = identity
    front_ca, front_cert, front_key = frontend
    token = os.urandom(32).hex()
    project = "pilot"
    spec = drill.build_project_spec(project, token, economy_bytes=32 << 20)
    marker = os.urandom(16)
    challenge = os.urandom(16)
    data = drill.make_private_dir(directory / "harbor-data")

    # Observe the real ingress's outbound TLS session at a one-shot test
    # peer. The real economy worker and its persisted marker are checked separately.
    def observe_worker(listener):
        context = tls_context(ssl.PROTOCOL_TLS_SERVER)
        context.num_tickets = 0
        context.load_cert_chain(cert, key)
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(5)
            with context.wrap_socket(connection, server_side=True) as peer:
                details = tls_details(peer, sigalg)
                deadline = time.monotonic() + 5
                length = int.from_bytes(sdk._read_exact(peer, 4, deadline), "big")
                if not 0 < length <= sdk.MAX_FRAME_BYTES:
                    raise RuntimeError("Invalid Harbor worker request size")
                request = json.loads(sdk._read_exact(peer, length, deadline))
                if request != dict(version=sdk.PROTOCOL_VERSION, project=project,
                                   credential="operator", token=token,
                                   operation=dict(op="kv_get", key="worker-proof")):
                    raise RuntimeError("Unexpected Harbor worker request")
                reply = json.dumps(dict(ok=True, result=challenge.hex())).encode()
                peer.sendall(len(reply).to_bytes(4, "big") + reply)
                return details

    def worker(stack, leaf, leaf_key=key):
        config = drill.write_server_config(
            directory / "worker.json", data_root=data, tls_cert=leaf, tls_key=leaf_key,
            projects=[spec],
        )
        return drill.start_server(stack, binary, config, label, [])[1]

    def exercise(port, case, trust, hostname, crl=None):
        # A short private path keeps the socket within macOS sockaddr_un.
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp"))).resolve()
            connected = threading.Event()
            expired_front = case == "expired ingress"
            leaf = front_cert.with_name("expired.pem") if expired_front else front_cert
            ingress = start_ingress(
                stack, binary, root, port, trust, [spec], worker_name=hostname,
                ingress_identity=(leaf, front_key), on_connect=connected.set, worker_crl=crl,
            )
            if expired_front:
                check_expired_peers(sdk, ingress, project, token, front_ca, f"{label} Harbor", clients)
                if connected.is_set():
                    raise RuntimeError("Expired ingress trial unexpectedly contacted worker")
                return
            client = drill.make_client(sdk, port=ingress, project=project, token=token, ca_file=front_ca)
            with client.open_session() as session:
                details = tls_details(session._stream, sigalg)
                if case == "observe worker":
                    if session.kv_get("worker-proof") != challenge:
                        raise RuntimeError("Harbor worker probe response mismatch")
                    return
                if case == "recovered":
                    if session.kv_get("proof") != marker:
                        raise RuntimeError("Harbor recovery readback mismatch")
                    print(f"PASSED {label} Harbor restored route readback" + (f" with {crl.name}" if crl else ""))
                    return
                if case != "valid":
                    try:
                        session.kv_put("proof", b"unexpected")
                    except sdk.ServerError as error:
                        if error.code != "unavailable":
                            raise
                        if not connected.is_set():
                            raise RuntimeError("Route failed before worker connection") from error
                        print(f"REJECTED {label} Harbor worker {case} (expected): unavailable")
                        return
                    raise RuntimeError(f"Harbor forwarded a write with {case}")
                session.kv_put("proof", marker)
                if session.kv_get("proof") != marker:
                    raise RuntimeError("Harbor readback mismatch")
            print(f"PASSED {label} Harbor Python SDK: {details}, authenticated KV round trip")
            reject_downgrade(f"{label} Harbor ingress", ingress, front_ca)
            check_peers(sdk, ingress, project, token, front_ca, ca, f"{label} Harbor", clients)

    with ExitStack() as stack:
        port = worker(stack, cert)
        exercise(port, "valid", ca, "localhost")
        exercise(port, "expired ingress", ca, "localhost")
        exercise(port, "wrong root", front_ca, "localhost")
        exercise(port, "wrong name", ca, "wrong-name.invalid")
        if worker_crl:
            lists = directory / "server-crl"
            exercise(port, "recovered", ca, "localhost", lists / "current.der")
            for item in ("stale", "damaged", "other/current"):
                exercise(port, f"{item} CRL", ca, "localhost", lists / f"{item}.der")
    if worker_crl:
        with ExitStack() as stack:
            port = worker(stack, lists / "second.pem", lists / "second.key")
            exercise(port, "recovered", ca, "localhost", lists / "before.der")
            exercise(port, "revoked serial", ca, "localhost", lists / "current.der")
    with socket.create_server(("127.0.0.1", 0)) as listener, ThreadPoolExecutor(1) as pool:
        listener.settimeout(10)
        result = pool.submit(observe_worker, listener)
        exercise(listener.getsockname()[1], "observe worker", ca, "localhost")
        print(f"PASSED {label} Harbor ingress to test worker: {result.result()}, framed KV read")
    restricted_worker(identity, exercise)
    with ExitStack() as stack:
        port = worker(stack, directory / "expired.pem")
        check_expired_peers(sdk, port, project, token, ca, f"{label} worker control", [])
        exercise(port, "expired leaf", ca, "localhost")
    with ExitStack() as stack:
        port = worker(stack, cert)
        direct = drill.make_client(sdk, port=port, project=project, token=token, ca_file=ca)
        if direct.kv_get("proof") != marker:
            raise RuntimeError("Harbor worker marker changed across rejected writes or restart")
        print(f"PASSED {label} Harbor worker original marker after restart")
        exercise(port, "recovered", ca, "localhost")


def probe_layout_crl(binary, sdk, label, directory, identity, frontend, *, leaf_crl=None):
    """Hold the old group until both replacement shards pass worker TLS checks."""
    # For a three-level chain keep the leaf issuer list fixed while
    # alternating the root's list for the intermediate.
    field = "worker_issuer_crl" if leaf_crl is not None else "worker_crl"
    ca, cert, key = identity
    front_ca, front_cert, front_key = frontend
    lists = directory / "server-crl"
    token = os.urandom(32).hex()
    public = drill.build_project_spec("events", token)
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        active, candidate = root / "active", root / "candidate"
        secret = root / "probe.key"
        secret.write_bytes(bytes.fromhex(token))
        secret.chmod(0o600)
        receipt = os.urandom(32)
        (root / "reshard-cutover.receipt").write_bytes(receipt)
        contacted = threading.Event()

        def shards(layout, crl, callback=None):
            routes = []
            for index in range(2):
                name = f"{layout}-{index}"
                spec = drill.build_project_spec(name, token)
                spec["kv_shard"] = dict(layout=layout, index=index, count=2)
                config = drill.write_server_config(
                    root / f"{name}.json", data_root=drill.make_private_dir(root / f"data-{name}"),
                    tls_cert=cert, tls_key=key, projects=[spec],
                )
                _, port = drill.start_server(stack, binary, config, name, [])
                routes.extend(start_routes(stack, root, port, ca, [spec], worker_crl=leaf_crl,
                                           on_connect=callback if index == 0 else None))
                routes[-1][field] = str(crl)
            return [dict(route=dict(r, router_uid=None, max_in_flight=None), probe_credential="operator", probe_token_file=str(secret))
                    for r in routes]

        def save(path, manifest):
            stage = root / "stage"
            stage.write_text(json.dumps(manifest))
            stage.chmod(0o600)
            stage.replace(path)

        initial = dict(generation=0, layout="old", shards=shards("old", lists / "current.der"))
        save(active, initial)
        replacement = dict(generation=1, layout="next", previous_layout="old",
                           activation=dict(directory=str(root), id=receipt.hex()),
                           shards=shards("next", lists / "stale.der", contacted.set))

        def connect(scope):
            group = dict(id="events", active=str(active), candidate=str(candidate))
            port = launch_ingress(scope, binary, root, front_cert, [public], [],
                                  tls_key=front_key, groups=[group])
            return drill.make_client(sdk, port=port, project="events", token=token, ca_file=front_ca)

        with ExitStack() as scope:
            client = connect(scope)
            client.kv_put("marker", b"old", kv_layout="old")
            save(candidate, replacement)
            # One refresh can connect twice to shard zero (status and GET).
            # A third contact requires another attempt at this candidate.
            for _ in range(3):
                if not contacted.wait(6):
                    raise RuntimeError("Candidate worker was not probed")
                contacted.clear()
            if json.loads(active.read_text()) != initial or client.kv_get("marker", kv_layout="old") != b"old":
                raise RuntimeError("Expired worker CRL displaced active KV routing")
            for shard in replacement["shards"]:
                shard["route"][field] = str(lists / "current.der")
            save(candidate, replacement)
            deadline = time.monotonic() + 8
            while True:
                try:
                    value = client.kv_get("marker", kv_layout="next")
                except sdk.ServerError as error:
                    if error.code != "wrong_shard" or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
                else:
                    if value is not None:
                        raise RuntimeError("Expected a fresh worker layout")
                    break
            saved = json.loads(active.read_text())
            if saved["generation"] != 1 or saved["shards"] != replacement["shards"]:
                raise RuntimeError("Worker CRL settings lost during layout publication")
            client.kv_put("marker", b"next", kv_layout="next")
        with ExitStack() as scope:
            if connect(scope).kv_get("marker", kv_layout="next") != b"next":
                raise RuntimeError("Activated route did not survive restart")
        print(f"PASSED {label} Harbor KV stale CRL held old route, current CRL activated and reopened")


def check_data_keys(sdk, port, ca, manager, request):
    """Only retry reads during policy propagation. Mutations run exactly once."""

    def change(op, **fields):
        response, _ = request(manager, operation=dict(op=op, id="reader", **fields))
        if response.get("ok") is not True:
            raise RuntimeError(f"Data key {op} failed")
        if op == "revoke":
            if response["result"] is not None:
                raise RuntimeError("Unexpected revoke response")
            return
        return sdk.Client(host="127.0.0.1", port=port, server_name="localhost", project="alpha",
                          credential="reader", token=response["result"]["token"], ca_file=str(ca))

    def await_read(client, allowed):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if client.kv_get("marker") is not None:
                    raise RuntimeError("Refused write altered the marker")
                if allowed:
                    return
            except sdk.ServerError as error:
                if error.code != "unauthorized":
                    raise
                if not allowed:
                    return
            time.sleep(0.03)
        raise RuntimeError("Data-key change failed to propagate")

    old = change("issue", role="read", expires_unix_seconds=4102444700)
    await_read(old, True)
    try:
        old.kv_put("marker", b"unexpected")
    except sdk.ServerError as error:
        if error.code != "forbidden":
            raise
    else:
        raise RuntimeError("Read-only key allowed a write")
    new = change("rotate", expires_unix_seconds=4102444701)
    await_read(new, True)
    await_read(old, False)
    change("revoke")
    await_read(new, False)


def revocation_fixture(openssl, root, config, ca, key_args):
    """Issue a second leaf and a full CRL for the same issuer."""
    cert, key, csr = (root / name for name in ("second.pem", "second.key", "second.csr"))
    run(openssl, "genpkey", *key_args, "-out", key)
    run(openssl, "req", "-new", "-key", key, "-out", csr, "-config", config,
        "-subj", "/CN=Second operator")
    run(openssl, "x509", "-req", "-in", csr, "-CA", ca, "-CAkey", ca.with_suffix(".key"),
        "-out", cert, "-extfile", config, "-extensions", "leaf", "-days", "1")
    index = root / "index"
    index.touch()
    number = root / "crlnumber"
    number.write_text("01\n", encoding="ascii")
    authority = root / "ca.cnf"
    authority.write_text(f"""[ca]
default_ca = pilot
[pilot]
certificate = {ca}
private_key = {ca.with_suffix(".key")}
database = {index}
crlnumber = {number}
default_md = default
default_crl_days = 1
""", encoding="utf-8")
    command = (openssl, "ca", "-config", authority, "-batch")
    run(*command, "-gencrl", "-out", root / "before.crl")
    run(openssl, "crl", "-in", root / "before.crl", "-outform", "DER", "-out", root / "before.der")
    run(*command, "-revoke", cert)
    for name, opts in (
        ("current", []),
        ("stale", ["-crl_lastupdate", "200101000000Z", "-crl_nextupdate", "200102000000Z"]),
    ):
        pem = root / f"{name}.crl"
        run(*command, "-gencrl", *opts, "-out", pem)
        run(openssl, "crl", "-in", pem, "-outform", "DER", "-out", root / f"{name}.der")
    return cert, key


def router_probe(root, project, port, token, limit):
    """Use the real readiness callback and a private, replaceable CA bundle."""
    sys.path.insert(0, str(ROOT / "deploy/harbor"))
    try:
        from route import readiness_probe, settings_from
    finally:
        sys.path.pop(0)
    secret = root / "probe-token"
    secret.write_text(token)
    secret.chmod(0o600)
    bundle = root / "probe.pem"
    config = root / "route.json"
    config.write_text(json.dumps(dict(
        preferred_worker="local", port=port, idle_seconds=10, ready_timeout_seconds=5,
        max_connections=4, connection_seconds=10, server_name="localhost",
        ca_file=str(bundle), probe_token_file=str(secret), probe_credential="operator",
        check_server_crl=True,
    )))
    config.chmod(0o600)
    settings = settings_from(config, ["local"])
    healthy = readiness_probe(project, limit, settings)
    too_small = readiness_probe(project, limit - 1, settings)

    def check(source, expected):
        stage = root / "probe.tmp"
        stage.write_bytes(source.read_bytes())
        stage.replace(bundle)
        endpoint = ("127.0.0.1", port)
        if healthy(endpoint, 5) is not expected or too_small(endpoint, 5):
            raise RuntimeError(f"Unexpected router readiness with {source.name}")

    return check


def probe_server_crl(binary, sdk, openssl, directory, identity, key_args, label, sigalg,
                     node, rust_client, worker_crl, router_volume):
    """Exercise the SDK's leaf policy with fresh connections and a shared issuer."""
    ca, cert, key = identity
    root = drill.make_private_dir(directory / "server-crl")
    revoked = revocation_fixture(openssl, root, directory.parent / "cert.cnf", ca, key_args)
    token = os.urandom(32).hex()
    project = "server-crl"
    if node or rust_client or worker_crl:
        # A well-formed list from an unrelated issuer must not satisfy the check.
        other = drill.make_private_dir(root / "other")
        other_ca, _ = issue_root(openssl, directory.parent / "cert.cnf", other / "other", key_args)
        revocation_fixture(openssl, other, directory.parent / "cert.cnf", other_ca, key_args)
    # Corrupt only the signature, preserving the issuer, dates and serial list.
    damaged = bytearray((root / "current.der").read_bytes())
    damaged[-1] ^= 1
    (root / "damaged.der").write_bytes(damaged)
    run(openssl, "crl", "-inform", "DER", "-in", root / "damaged.der", "-out", root / "damaged.crl")
    bundles = {"missing": ca}
    for name in ("before", "current", "stale", "damaged"):
        bundles[name] = root / f"{name}.pem"
        bundles[name].write_bytes(ca.read_bytes() + (root / f"{name}.crl").read_bytes())

    for name, pair in (("sibling", (cert, key)), ("revoked", revoked)):
        spec = drill.build_project_spec(project, token)
        data_root = drill.make_private_dir(root / name)
        if router_volume:
            data_root = router_volume.parent
            stats = os.statvfs(router_volume)
            spec["max_volume_bytes"] = stats.f_blocks * stats.f_frsize
        config = drill.write_server_config(
            root / f"{name}.json", data_root=data_root,
            tls_cert=pair[0], tls_key=pair[1], projects=[spec],
        )
        with ExitStack() as stack:
            _, port = drill.start_server(stack, binary, config, name, [])
            if node:
                subprocess.run(
                    [node, Path(__file__).with_name("tls_server_crl_node.mjs")],
                    input=json.dumps(dict(port=port, project=project, token=token, ca=str(ca),
                                          directory=str(root), label=label, leaf=name)),
                    text=True, check=True, stderr=subprocess.PIPE, timeout=25,
                )
            if rust_client:
                subprocess.run(
                    [rust_client.resolve(strict=True)],
                    input=json.dumps(dict(port=port, project=project, token=token, ca=str(ca),
                                          crlDirectory=str(root), label=label, leaf=name)),
                    text=True, check=True, stderr=subprocess.PIPE, timeout=25,
                )
            if router_volume:
                probe = router_probe(root, project, port, token, spec["max_volume_bytes"])
            # OpenSSL verification errors for missing CRL, expiry, bad signature and revoked leaf.
            for bundle, expected in (("missing", 3), ("stale", 12), ("damaged", 8),
                                     ("before", None),
                                     ("current", 23 if name == "revoked" else None)):
                client = sdk.Client(host="127.0.0.1", port=port, server_name="localhost",
                                    project=project, credential="operator", token=token,
                                    ca_file=bundles[bundle], check_server_crl=True)
                for session in (False, True):
                    try:
                        if session:
                            with client.open_session() as peer:
                                tls_details(peer._stream, sigalg)
                                status = peer.project_status()
                        else:
                            status = client.project_status()
                    except sdk.ConnectError as error:
                        cause = error.__cause__
                        if (expected is None or not isinstance(cause, ssl.SSLCertVerificationError)
                                or cause.verify_code != expected):
                            raise
                    else:
                        if expected is not None or status["storage"] != "open":
                            raise RuntimeError(f"Unexpected {label} {name} result with {bundle} CRL")
                if router_volume:
                    probe(bundles[bundle], expected is None)
                    print(f"PASSED {label} router {name}, {bundle} CRL, ready={expected is None}, lower limit refused")
                print(f"PASSED {label} server {name}, {bundle} CRL, request and session: "
                      f"{expected or 'open'}")


def reload_gateway(proc, *, success):
    import select
    import signal

    proc.send_signal(signal.SIGHUP)
    if not select.select([proc.stderr], [], [], 5)[0]:
        raise RuntimeError("No key gateway reload acknowledgement")
    expected = ("configuration reloaded" if success
                else "reload failed, keeping previous configuration")
    if proc.stderr.readline().strip() != f"emda-server key API TLS {expected}":
        raise RuntimeError("Unexpected key gateway reload outcome")


def reject_client(connect, reason):
    try:
        connect()
    except ssl.SSLError as error:
        if alert_reason(error) != reason:
            raise
    else:
        raise RuntimeError(f"Missing management TLS refusal: {reason}")


def probe_management(binary, sdk, openssl, directory, identity, key_args, label, sigalg):
    """Exercise the actual key authority using disposable files and separate issuers."""

    ca, cert, key = identity
    root = drill.make_private_dir(directory / "management")
    client_config = root / "client.cnf"
    client_config.write_text(CERT_CONFIG.replace("serverAuth", "clientAuth"), encoding="ascii")
    client_ca, client_cert, client_key = issue_identity(
        openssl, client_config, drill.make_private_dir(root / "operator"), key_args, client=True,
    )
    other_ca, other_cert, other_key = issue_identity(
        openssl, client_config, drill.make_private_dir(root / "untrusted"), key_args, client=True,
    )
    policy, accounts, grants, gateway = (root / name for name in (
        "policy.json", "accounts.json", "grants.json", "gateway.json",
    ))
    projects = [drill.build_project_spec(name, os.urandom(32).hex()) for name in ("alpha", "beta")]
    for spec in projects:
        del spec["credentials"]
    config = drill.write_server_config(
        root / "server.json", data_root=drill.make_private_dir(root / "data"),
        tls_cert=cert, tls_key=key, projects=projects,
    )

    def save(path, value):
        path.write_text(json.dumps(value), encoding="utf-8")
        path.chmod(0o600)

    save(config, dict(json.loads(config.read_text()), credentials_file=str(policy), credentials_poll_ms=100))
    save(policy, {"projects": [dict(id=p["id"], credentials=[]) for p in projects]})
    initial = policy.read_bytes()
    save(accounts, {"accounts": []})
    save(grants, {"alpha": "manage_read"})
    save(gateway, dict(bind="127.0.0.1:0", tls_cert=str(cert), tls_key=str(key),
                       client_ca=str(client_ca), max_connections=8, timeout_ms=5000))
    manage = (binary, "key-accounts", config, accounts)
    token = run(*manage, "issue", "operator", "4102444800", grants)
    expired = client_cert.with_name("expired.pem")

    def request(secret, *, peer=(client_cert, client_key), project="alpha", operation=None,
                classical=False, other_cipher=False, trust=ca, expect_alert=False):
        ctx = tls_context(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=trust)
        if classical:
            ctx.set_groups("X25519")
        if other_cipher:
            ctx.set_ciphersuites("TLS_AES_128_GCM_SHA256")
        if peer:
            ctx.load_cert_chain(*peer)
        body = json.dumps(dict(account="operator", token=secret, project=project,
                               operation=operation or {"op": "list"})).encode()
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            with ctx.wrap_socket(sock, server_hostname="localhost") as stream:
                if expect_alert:
                    # TLS 1.3 client authentication can fail after wrap_socket.
                    # Writing now can race close and hide the specific alert
                    # behind a TCP reset. EOF, timeout and data all fail.
                    stream.recv(1)
                    raise RuntimeError("Missing management TLS alert")
                stream.sendall(len(body).to_bytes(4, "big") + body)
                with stream.makefile("rb") as incoming:
                    header = incoming.read(4)
                    size = int.from_bytes(header, "big")
                    if len(header) != 4 or not 0 < size <= 1024 * 1024:
                        raise RuntimeError("Invalid management response frame")
                    response = incoming.read(size)
                    if len(response) != size:
                        raise RuntimeError("Truncated management response")
                details = tls_details(stream, sigalg)
                if stream.client_sigalg() != sigalg:
                    raise RuntimeError(f"Unexpected client signature: {stream.client_sigalg()}")
                return json.loads(response), details

    def expect(secret, error=None, **options):
        response, details = request(secret, **options)
        expected = {"ok": False, "error": error} if error else {"ok": True, "result": []}
        if response != expected:
            raise RuntimeError(f"Unexpected management outcome, expected {error or 'empty list'}")
        return details

    def start(stack):
        proc = subprocess.Popen(
            [binary, "key-api-tls", config, accounts, policy, gateway],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, umask=0o077,
        )
        stack.callback(drill.stop_server, proc, "management")
        return drill.wait_ready_port(proc), proc

    second = revocation_fixture(openssl, root, client_config, client_ca, key_args)
    with ExitStack() as stack:
        port, _ = start(stack)
        expect(token, peer=second)
    settings = json.loads(gateway.read_text())
    bad_signature = bytearray((root / "current.der").read_bytes())
    bad_signature[-1] ^= 1
    (root / "tampered.der").write_bytes(bad_signature)
    revocation_fixture(openssl, drill.make_private_dir(root / "foreign"), client_config,
                       other_ca, key_args)
    for name, reason in (
        ("stale", "TLSV1_ALERT_UNKNOWN_CA"),
        ("tampered", "TLS_ALERT_HANDSHAKE_FAILURE"),
        ("foreign/current", "TLSV1_ALERT_UNKNOWN_CA"),
    ):
        save(gateway, dict(settings, client_crl=f"{name}.der"))
        with ExitStack() as stack:
            port, _ = start(stack)
            try:
                request(token, expect_alert=True)
            except ssl.SSLError as error:
                if alert_reason(error) != reason:
                    raise
                print(f"REJECTED {label} management {name} CRL (expected): {error.reason}")
            else:
                raise RuntimeError(f"Management accepted {name} CRL")
    # Use a separate listener so later checks can still exercise the initial
    # issuer without rolling back an in-use revocation list.
    def publish(name, source):
        temporary = root / (name + ".new")
        temporary.write_bytes(source.read_bytes())
        temporary.chmod(0o600)
        temporary.replace(root / name)

    publish("live.pem", cert)
    publish("live.key", key)
    publish("live-ca.pem", client_ca)
    publish("live.der", root / "before.der")
    save(gateway, dict(settings, tls_cert="live.pem", tls_key="live.key",
                       client_ca="live-ca.pem", client_crl="live.der"))
    server_config = root / "server.cnf"
    server_config.write_text(CERT_CONFIG, encoding="ascii")
    new_ca, new_cert, new_key = issue_identity(
        openssl, server_config, drill.make_private_dir(root / "replacement"), key_args,
    )
    with ExitStack() as stack:
        port, proc = start(stack)
        expect(token)
        expect(token, peer=second)
        # Even an edited gateway.json cannot disable the configured list.
        save(gateway, settings)
        publish("live.der", root / "current.der")
        reload_gateway(proc, success=True)
        expect(token)
        reject_client(lambda: request(token, expect_alert=True, peer=second), "TLS_ALERT_CERTIFICATE_REVOKED")
        print(f"PASSED {label} live CRL reload, revoked serial refused, sibling retained")

        # A mismatched key and a broken CRL must leave the old identity and
        # revocation policy together, without accepting a partial update.
        publish("live.pem", new_cert)
        reload_gateway(proc, success=False)
        expect(token)
        publish("live.key", new_key)
        (root / "live.der").write_bytes(b"invalid")
        reload_gateway(proc, success=False)
        expect(token)
        reject_client(lambda: request(token, expect_alert=True, peer=second), "TLS_ALERT_CERTIFICATE_REVOKED")
        print(f"PASSED {label} mismatched key and malformed CRL retained previous TLS policy")

        publish("live-ca.pem", other_ca)
        publish("live.der", root / "foreign/current.der")
        reload_gateway(proc, success=True)
        replacement = (other_cert, other_key)
        expect(token, peer=replacement, trust=new_ca)
        reject_client(lambda: request(token, expect_alert=True, trust=new_ca), "TLSV1_ALERT_UNKNOWN_CA")
        try:
            request(token, peer=replacement)
        except ssl.SSLCertVerificationError as error:
            if error.verify_code != 20:
                raise
        else:
            raise RuntimeError("Retired server trust unexpectedly succeeded")
        print(f"PASSED {label} live server identity and client CA rotation, retired trust refused")

    save(gateway, dict(settings, client_crl="current.der"))
    with ExitStack() as stack:
        port, _ = start(stack)
        details = expect(token)
        print(f"PASSED {label} management mTLS: {details}, client_sigalg={sigalg}, list")
        for case, options, reason in (
            ("revoked serial", {"peer": second}, "TLS_ALERT_CERTIFICATE_REVOKED"),
            ("no certificate", {"peer": None}, "TLSV13_ALERT_CERTIFICATE_REQUIRED"),
            ("untrusted issuer", {"peer": (other_cert, other_key)}, "TLSV1_ALERT_UNKNOWN_CA"),
            ("expired leaf", {"peer": (expired, client_key)}, "TLS_ALERT_CERTIFICATE_EXPIRED"),
            ("classical only", {"classical": True}, "TLS_ALERT_HANDSHAKE_FAILURE"),
            ("AES-128 only", {"other_cipher": True}, "TLS_ALERT_HANDSHAKE_FAILURE"),
        ):
            try:
                request(token, expect_alert=True, **options)
            except ssl.SSLError as error:
                if alert_reason(error) != reason:
                    raise
                print(f"REJECTED {label} management {case} (expected): {error.reason}")
            else:
                raise RuntimeError(f"Management accepted {case}")
        expect(os.urandom(32).hex(), "unauthorized")
        expect(token, "forbidden", project="beta")
        expect(token, "forbidden", operation=dict(op="issue", id="writer", role="write",
                                                  expires_unix_seconds=4102444700))
        if policy.read_bytes() != initial:
            raise RuntimeError("Rejected requests changed the project policy")
        print(f"REJECTED {label} management invalid token, other project and writer grant (expected)")
        _, data_port = drill.start_server(stack, binary, config, "management data", [])
        check_data_keys(sdk, data_port, ca, token, request)
        expect(token)
        print(f"PASSED {label} live data-key issue, read-only access, rotation and revocation")
        final_policy = policy.read_bytes()
        rotated = run(*manage, "rotate", "operator", "4102444801")
        expect(token, "unauthorized")
        expect(rotated)
        run(*manage, "revoke", "operator")
        expect(rotated, "unauthorized")
        if policy.read_bytes() != final_policy:
            raise RuntimeError("Account changes altered the data-key policy")
        print(f"PASSED {label} management grants, live token rotation and revocation, data-key policy preserved")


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
    parser.add_argument("--harbor", action="store_true", help="also test a real ingress and economy worker")
    parser.add_argument("--router-volume", type=Path,
                        help="also test readiness on a private empty ext mount named server-crl (disposable)")
    parser.add_argument("--worker-crl", action="store_true", help="test ingress worker revocation with --harbor")
    parser.add_argument("--management", action="store_true", help="exercise the mutual TLS key gateway")
    args = parser.parse_args()
    if args.router_volume:
        volume = args.router_volume
        if (not volume.is_absolute() or volume.name != "server-crl" or volume.resolve() != volume
                or not volume.is_mount() or any(volume.iterdir())
                or any(p.stat().st_uid != os.geteuid() or p.stat().st_mode & 0o077
                       for p in (volume, volume.parent))):
            parser.error("--router-volume requires a private empty server-crl mount under a private parent")
    if args.worker_crl and not args.harbor:
        parser.error("--worker-crl requires --harbor")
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
                probe_server_crl(binary, sdk, openssl, case_dir, identity, key_args, label, sigalg,
                                 args.node, args.rust_client, args.worker_crl, args.router_volume)
                if args.management:
                    probe_management(binary, sdk, openssl, case_dir, identity, key_args, label, sigalg)
                if args.harbor:
                    front = drill.make_private_dir(case_dir / "ingress")
                    frontend = issue_identity(openssl, config, front, key_args)
                    probe_harbor(binary, sdk, label, case_dir, identity, frontend, sigalg, clients, args.worker_crl)
                    if args.worker_crl:
                        probe_layout_crl(binary, sdk, label, case_dir, identity, frontend)
            if experimental:
                ml_dsa_passed = memory_ok and server_ok
    if args.require_ml_dsa and not ml_dsa_passed:
        sys.exit("ERROR ML-DSA-65 did not pass both probes")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"ERROR {error}: {error.stderr.strip()}")

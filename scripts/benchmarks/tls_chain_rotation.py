#!/usr/bin/env python3.15
"""Rotate ML-DSA-65 root -> intermediate -> leaf chains on live loopback listeners.

Run with Homebrew Python 3.15 and EMDA_SERVER set to an existing build. The
same sequence runs against a direct server, then the client-facing identity of
a real Harbor ingress. A last phase keeps that identity fixed and rotates the
worker behind it, restarting ingress for each worker trust change. Expired
intermediates and roots are issued with past dates, so no clock changes. All
keys and data are disposable. Any unexpected outcome, including missing ML-DSA-65
support, fails the run.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import socket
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
EXPIRED = 10  # X509_V_ERR_CERT_HAS_EXPIRED.
# The alerts ingress sends its worker for the same faults, as spelled by
# pilot.alert_reason: OpenSSL 3.5 and 4.x name the expiry alert differently.
WORKER_ALERTS = {BAD_SIGNATURE: "TLSV1_ALERT_DECRYPT_ERROR", UNKNOWN_ISSUER: "TLSV1_ALERT_UNKNOWN_CA",
                 EXPIRED: "TLS_ALERT_CERTIFICATE_EXPIRED"}
# The case each client helper is asked to confirm.
CLIENT_CASES = {BAD_SIGNATURE: "signature", UNKNOWN_ISSUER: "missing", EXPIRED: "expired"}
EXPIRED_DATES = ("-not_before", "200101000000Z", "-not_after", "200102000000Z")
CHAIN_CONFIG = pilot.CERT_CONFIG.replace("pathlen:0", "pathlen:1") + """\
[intermediate]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = {skid}
authorityKeyIdentifier = keyid:always
"""


@dataclass(frozen=True)
class Identity:
    root: Path
    intermediate: Path
    leaf: Path
    key: Path

    def ders(self):
        return [ssl.PEM_cert_to_DER_cert(path.read_text(encoding="ascii"))
                for path in (self.leaf, self.intermediate, self.root)]


@dataclass(frozen=True)
class Chain(Identity):
    lookalike: Path  # Same issuer, subject and key identifier, but another key.
    # Reissues of the two CA certificates that differ only in serial and dates.
    expired_intermediate: Path
    expired_root: Path


def bundle(*paths):
    return b"".join(path.read_bytes() for path in paths)


def issue_chain(openssl, directory, name, *, key_args=pilot.ML_DSA):
    drill.make_private_dir(directory)
    config = directory / "chain.cnf"
    config.write_text(CHAIN_CONFIG.format(skid="hash"), encoding="ascii")
    root, root_key = pilot.issue_root(openssl, config, directory / f"{name}-root", key_args)

    def sign(cert, csr, section, issuer, issuer_key, settings=config, validity=("-days", "1")):
        pilot.run(openssl, "x509", "-req", "-in", csr, "-CA", issuer, "-CAkey", issuer_key,
                  "-out", cert, "-extfile", settings, "-extensions", section, *validity)

    def issue(stem, subject, section, issuer, issuer_key, settings=config):
        cert, key, csr = (directory / f"{stem}.{kind}" for kind in ("pem", "key", "csr"))
        pilot.run(openssl, "genpkey", *key_args, "-out", key)
        pilot.run(openssl, "req", "-new", "-key", key, "-out", csr, "-config", settings,
                  "-subj", f"/CN={subject}")
        sign(cert, csr, section, issuer, issuer_key, settings)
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

    # The same keys and names keep the valid leaf and its counterpart unchanged.
    expired_intermediate, expired_root = (
        directory / f"expired-{name}.pem" for name in ("intermediate", "root"))
    sign(expired_intermediate, directory / "intermediate.csr", "intermediate", root, root_key,
         validity=EXPIRED_DATES)
    root_csr = directory / "root.csr"
    pilot.run(openssl, "x509", "-x509toreq", "-in", root, "-signkey", root_key, "-out", root_csr)
    pilot.run(openssl, "x509", "-req", "-in", root_csr, "-signkey", root_key, "-out", expired_root,
              "-extfile", config, "-extensions", "ca", *EXPIRED_DATES)

    signature, public_key = {
        pilot.ML_DSA: ("ML-DSA-65", "ML-DSA-65"),
        pilot.P256: ("ecdsa-with-SHA256", "id-ecPublicKey"),
    }[key_args]
    for cert in (root, intermediate, leaf, lookalike, expired_intermediate, expired_root):
        text = pilot.run(openssl, "x509", "-in", cert, "-noout", "-text")
        if (text.count(f"Signature Algorithm: {signature}") != 2
                or text.count(f"Public Key Algorithm: {public_key}") != 1):
            raise RuntimeError(f"{cert.name} has unexpected key or signature algorithm")

    def verify(anchor, issuer, *options):
        return pilot.run(openssl, "verify", "-x509_strict", "-check_ss_sig", "-CAfile", anchor,
                         "-no-CApath", "-no-CAstore", "-untrusted", issuer, *options,
                         "-purpose", "sslserver", "-verify_hostname", "localhost", leaf)

    verify(root, intermediate)
    for anchor, issuer, depth in ((root, expired_intermediate, 1), (expired_root, intermediate, 2)):
        verify(anchor, issuer, "-no_check_time")  # The dates are the only fault.
        try:
            verify(anchor, issuer)
        except subprocess.CalledProcessError as error:
            if f"error {EXPIRED} at {depth} depth lookup" not in error.stderr:
                raise
        else:
            raise RuntimeError(f"OpenSSL accepted an expired certificate at depth {depth}")
    return Chain(root, intermediate, leaf, key, lookalike, expired_intermediate, expired_root)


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


def broken_paths(chain, other):
    """Presentations whose leaf matches the key but whose path cannot verify."""
    return (
        ("missing intermediate", (chain.leaf,), UNKNOWN_ISSUER),
        ("unrelated intermediate", (chain.leaf, other.intermediate), UNKNOWN_ISSUER),
        ("lookalike intermediate", (chain.leaf, chain.lookalike), BAD_SIGNATURE),
    )


def expired_paths(chain):
    """Presentations like broken_paths whose only fault is an expired issuer."""
    return (("expired intermediate", (chain.leaf, chain.expired_intermediate), EXPIRED),)


def issue_crls(openssl, home, chain):
    """Issue current, revoked and stale PEM lists for root and intermediate."""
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
        command = (openssl, "ca", "-config", config, "-batch")
        valid, revoked, stale = (directory / name for name in ("valid", "revoked", "stale"))
        pilot.run(*command, "-gencrl", "-out", valid)
        pilot.run(*command, "-gencrl", "-out", stale,
                  "-crl_lastupdate", "200101000000Z", "-crl_nextupdate", "200102000000Z")
        pilot.run(*command, "-revoke", subject)
        pilot.run(*command, "-gencrl", "-out", revoked)
        return valid, revoked, stale

    return (*lists(chain.root, chain.intermediate),
            *lists(chain.intermediate, chain.leaf))

def chain_lists(openssl, home, chain, other):
    root, revoked_ca, stale_ca, leaf, revoked_leaf, stale_leaf = issue_crls(openssl, home, chain)
    foreign_dir = drill.make_private_dir(home / "foreign")
    foreign = issue_crls(openssl, foreign_dir, other)[3]
    lists = {}
    for label, path in (("root", root), ("leaf", leaf), ("revoked_ca", revoked_ca),
                        ("revoked_leaf", revoked_leaf), ("stale_ca", stale_ca),
                        ("stale_leaf", stale_leaf), ("foreign", foreign)):
        der = path.with_suffix(".der")
        pilot.run(openssl, "crl", "-in", path, "-outform", "DER", "-out", der)
        lists[label] = str(der)
    raw = Path(lists["root"]).read_bytes()
    damaged = home / "damaged.der"
    damaged.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    lists["damaged"] = str(damaged)
    return lists


def check_clients(clients, listener, token, ca, marker, stage, expected="read", *, chain_crls=None):
    for name, command in clients:
        payload = dict(port=listener.port, project=PROJECT, token=token, ca=str(ca),
                       marker=marker.hex(), label=f"{listener.label} {stage}", rotation=expected)
        if expected == "chain-crls":
            payload["chainCrls"] = chain_crls
        sys.stdout.flush()
        result = subprocess.run(command, input=json.dumps(payload), text=True, timeout=15,
                                stdout=subprocess.PIPE, check=True)
        # An outdated helper or a no-op executable must not qualify a client.
        label = f"{payload['label']} {name}"
        if expected == "chain-crls":
            receipt = f"PASSED {label} chain CRLs request and session"
        elif expected == "read":
            receipt = f"PASSED {label} marker read"
        else:
            receipt = f"REJECTED {label} {expected} (expected)"
        if not any(line.split(": ", 1)[0] == receipt for line in result.stdout.splitlines()):
            raise RuntimeError(f"Missing client receipt for {label} ({expected})")
        print(result.stdout, end="")


def rotate(sdk, listener, token, old, new, trust, clients=(), chain_crls=None):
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

    def peers(stage, name, expected="read"):
        check_clients(clients, listener, token, trust[name], marker, stage, expected)

    client("old").kv_put("marker", marker)
    peers("old", "old")
    check_clients(clients, listener, token, old.root, marker, "old", "chain-crls", chain_crls=chain_crls)
    peers("old overlap", "overlap")
    peers("premature new trust", "new", "untrusted")
    details = accept("old", old)
    accept("overlap", old)
    refuse("new")
    pilot.reject_downgrade(f"{label} old chain", listener.port, trust["old"])
    print(f"PASSED {label} old chain: {details}; old and overlap trust read, new-only trust refused ({UNKNOWN_ISSUER})")

    # The listener cannot judge a client's trust path, so these reloads succeed.
    # The key still matches the leaf and only the peer can detect the fault.
    for case, presented, code in (*broken_paths(old, new), *expired_paths(old)):
        publish(listener.cert, bundle(*presented))
        listener.reload(success=True)
        peers(case, "overlap", CLIENT_CASES[code])
        for name in ("old", "overlap"):
            refuse(name, code)
        publish(listener.cert, bundle(old.leaf, old.intermediate))
        listener.reload(success=True)
        accept("old", old)
        print(f"REJECTED {label} {case} (expected): {code}; server reload accepted it, repaired chain reads")

    # Only this client's trust file differs, so the listener needs no change.
    expect_refusal(sdk, drill.make_client(sdk, port=listener.port, project=PROJECT, token=token,
                                          ca_file=old.expired_root), EXPIRED)
    for name, command in clients:
        check_clients([(name, command)], listener, token, old.expired_root, marker, "expired root",
                      "expired-root" if name == "Rust client" else "expired")
    accept("old", old)
    print(f"REJECTED {label} expired trust anchor by Python (expected): {EXPIRED}; valid root of the same key reads")

    publish(listener.cert, bundle(new.leaf, new.intermediate))
    listener.reload(success=False)
    accept("old", old)
    accept("overlap", old)
    refuse("new")
    pilot.reject_downgrade(f"{label} retained chain", listener.port, trust["old"])
    peers("retained", "old")
    print(f"PASSED {label} mismatched key reload failed, old chain retained")

    with client("overlap").open_session() as existing:
        check_session(existing, old, marker)
        publish(listener.key, new.key.read_bytes())
        listener.reload(success=True)
        details = accept("overlap", new)
        check_session(existing, old, marker)
    print(f"PASSED {label} rotated: {details}; overlap trust read, open session kept its old identity")

    peers("new overlap", "overlap")
    peers("new", "new")
    peers("retired old trust", "old", "untrusted")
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


def expect_unavailable(sdk, client, contacts, operation):
    """Require one refused worker handshake, not a missing route or lost reply."""
    before = len(contacts)
    with client.open_session() as session:
        try:
            operation(session)
        except sdk.ServerError as error:
            if error.code != "unavailable":
                raise
        else:
            raise RuntimeError("Ingress forwarded a request to an untrusted worker")
    if len(contacts) != before + 1:
        raise RuntimeError(f"Ingress made {len(contacts) - before} worker connections, expected 1")


class WorkerRoute:
    """One ingress process. Its front identity is fixed, its worker trust is read once."""

    def __init__(self, stack, binary, sdk, home, front, token, spec, worker_port, ca):
        self.sdk, self.front, self.token, self.contacts = sdk, front, token, []
        drill.make_private_dir(home)
        cert, key = install(home, front)
        routes = start_routes(stack, home, worker_port, ca, [spec],
                              on_connect=lambda: self.contacts.append(None))
        proc, port = launch_ingress_process(stack, binary, home, cert, [spec], routes, tls_key=key)
        self.listener = Listener("Harbor ingress", proc, port, cert, key)

    def client(self):
        return drill.make_client(self.sdk, port=self.listener.port, project=PROJECT,
                                 token=self.token, ca_file=self.front.root)

    def read(self, marker):
        before = len(self.contacts)
        with self.client().open_session() as session:
            check_session(session, self.front, marker)
        if len(self.contacts) != before + 1:
            raise RuntimeError("Ingress read did not use one fresh worker connection")

    def refuse(self):
        # The write must not reach storage. The next accepted read checks that.
        for operation in (lambda session: session.kv_get("marker"),
                          lambda session: session.kv_put("marker", b"unexpected")):
            expect_unavailable(self.sdk, self.client(), self.contacts, operation)
        if self.listener.proc.poll() is not None:
            raise RuntimeError("Ingress exited after refusing its worker")


def rotate_worker(binary, sdk, root, worker, token, spec, front, old, new, trust):
    """Rotate the identity and the trust of the connection behind ingress.

    Clients only see `unavailable`, so each refusal is paired with a direct
    client that uses the same trust and must report the exact OpenSSL error.
    """
    ca = root / "worker-ca.pem"  # The path in every ingress configuration.
    marker = os.urandom(16)

    def direct(name):
        return drill.make_client(sdk, port=worker.port, project=PROJECT, token=token,
                                 ca_file=trust[name])

    def present(chain, certs=None):
        publish(worker.key, chain.key.read_bytes())
        publish(worker.cert, bundle(*(certs or (chain.leaf, chain.intermediate))))
        worker.reload(success=True)

    def restart(stack, stage, name):
        publish(ca, trust[name].read_bytes())
        return WorkerRoute(stack, binary, sdk, root / stage, front, token, spec, worker.port, ca)

    def accept(route, chain):
        """Read the retained value, then one fresh value in each direction."""
        nonlocal marker
        route.read(marker)
        with direct("overlap").open_session() as session:
            details = check_session(session, chain, marker)
            marker = os.urandom(16)
            session.kv_put("marker", marker)
        route.read(marker)
        marker = os.urandom(16)
        route.client().kv_put("marker", marker)
        with direct("overlap").open_session() as session:
            check_session(session, chain, marker)
        return details

    def refuse(route, name, code=UNKNOWN_ISSUER):
        expect_refusal(sdk, direct(name), code)
        route.refuse()

    def refuse_broken(route, name, chain, other):
        for case, certs, code in (*broken_paths(chain, other), *expired_paths(chain)):
            present(chain, certs)
            refuse(route, name, code)
            present(chain)
            accept(route, chain)
            print(f"REJECTED Harbor worker {case} with {name} trust (expected): {code}, "
                  "ingress unavailable; repaired worker reads without an ingress restart")

    with direct("old").open_session() as session:
        session.kv_put("marker", marker)

    with ExitStack() as stack:
        route = restart(stack, "w1", "old")
        details = accept(route, old)
        print(f"PASSED Harbor worker old chain: {details}; old trust read")
        refuse_broken(route, "old", old, new)
        # SIGHUP reloads the ingress listener only, so staged trust stays inert.
        publish(ca, trust["overlap"].read_bytes())
        route.listener.reload(success=True)
        present(new)
        refuse(route, "old")
        present(old)
        accept(route, old)
        print("PASSED Harbor worker overlap trust ignored on SIGHUP, ingress restart required")

    with ExitStack() as stack:
        route = restart(stack, "w2", "overlap")
        accept(route, old)
        refuse_broken(route, "overlap", old, new)
        with route.client().open_session() as existing:
            check_session(existing, front, marker)
            present(new)
            check_session(existing, front, marker)
            details = accept(route, new)
            check_session(existing, front, marker)
        print(f"PASSED Harbor worker rotated: {details}; overlap trust read old and new "
              "without an ingress restart, open client session kept reading")
        publish(ca, trust["new"].read_bytes())
        route.listener.reload(success=True)
        present(old)
        accept(route, old)
        present(new)
        accept(route, new)
        print("PASSED Harbor worker retired root still trusted after SIGHUP, ingress restart required")

    with ExitStack() as stack:
        route = restart(stack, "w3", "new")
        accept(route, new)
        present(old)
        refuse(route, "new")
        present(new)
        accept(route, new)
        refuse_broken(route, "new", new, old)
        print(f"PASSED Harbor worker retirement: new-only trust read, retired worker refused ({UNKNOWN_ISSUER})")

    expect_refusal(sdk, direct("expired"), EXPIRED)
    try:
        with ExitStack() as stack:
            restart(stack, "w4", "expired")
    except RuntimeError as error:
        # The cleanup callback reports exit status over the readiness diagnostic.
        if ("exited with status 1" not in str(error)
                or "trust bundle is outside its validity window" not in str(error.__context__)):
            raise
    else:
        raise RuntimeError("Ingress started with an expired worker CA")
    with ExitStack() as stack:
        accept(restart(stack, "w5", "new"), new)
    print("REJECTED expired Harbor worker CA at startup, current CA restored reads and writes")
    if worker.proc.poll() is not None:
        raise RuntimeError("Harbor worker exited during rotation")


def observe_worker_alerts(binary, sdk, root, spec, token, front, old, new, trust):
    """Confirm why the real ingress refuses, using a TLS test peer as its worker."""
    challenge = os.urandom(16)

    def serve(listener, chain, certs):
        path = root / "observed.pem"
        path.write_bytes(bundle(*certs))
        context = pilot.tls_context(ssl.PROTOCOL_TLS_SERVER)
        context.num_tickets = 0
        context.load_cert_chain(path, chain.key)
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(5)
            with context.wrap_socket(connection, server_side=True) as peer:
                pilot.tls_details(peer, SIGALG)
                deadline = time.monotonic() + 5
                length = int.from_bytes(sdk._read_exact(peer, 4, deadline), "big")
                if not 0 < length <= sdk.MAX_FRAME_BYTES:
                    raise RuntimeError("Invalid Harbor worker request size")
                request = json.loads(sdk._read_exact(peer, length, deadline))
                if request["operation"] != dict(op="kv_get", key="marker") or request["token"] != token:
                    raise RuntimeError("Unexpected Harbor worker request")
                reply = json.dumps(dict(ok=True, result=challenge.hex())).encode()
                peer.sendall(len(reply).to_bytes(4, "big") + reply)

    for index, (name, chain, other) in enumerate(
            (("old", old, new), ("overlap", old, new), ("new", new, old))):
        with (ExitStack() as stack, socket.create_server(("127.0.0.1", 0)) as listener,
              ThreadPoolExecutor(1) as pool):
            listener.settimeout(10)
            route = WorkerRoute(stack, binary, sdk, root / f"o{index}", front, token, spec,
                                listener.getsockname()[1], trust[name])
            cases = [*broken_paths(chain, other), *expired_paths(chain)]
            if name != "overlap":
                cases.append(("untrusted root", (other.leaf, other.intermediate), UNKNOWN_ISSUER))
            for case, certs, code in cases:
                owner = other if case == "untrusted root" else chain
                result = pool.submit(serve, listener, owner, certs)
                expect_unavailable(sdk, route.client(), route.contacts,
                                   lambda session: session.kv_get("marker"))
                try:
                    result.result()
                except ssl.SSLError as error:
                    if pilot.alert_reason(error) != WORKER_ALERTS[code]:
                        raise
                else:
                    raise RuntimeError(f"Ingress completed a worker handshake with {case}")
                print(f"REJECTED Harbor ingress to test worker, {name} trust, {case} (expected): {WORKER_ALERTS[code]}")
            # The same peer with a complete chain proves the faults were isolated.
            result = pool.submit(serve, listener, chain, (chain.leaf, chain.intermediate))
            route.read(challenge)
            result.result()
    print("PASSED Harbor ingress to test worker: complete chains read under old, overlap and new trust")


def probe(binary, sdk, openssl, root, clients=()):
    old, new, worker = (issue_chain(openssl, root / name, name) for name in ("old", "new", "worker"))
    print("PASSED ML-DSA-65 root -> intermediate -> leaf: 3 hierarchies, OpenSSL strict verification")
    chain_crls = None
    if clients:
        chain_crls = chain_lists(openssl, root, old, new)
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
        rotate(sdk, Listener("direct", *serve(stack, "direct", old, spec)), token, old, new, trust, clients, chain_crls)

    token = os.urandom(32).hex()
    with ExitStack() as stack:
        spec = drill.build_project_spec(PROJECT, token, economy_bytes=32 << 20)
        _, port, _, _ = serve(stack, "upstream", worker, spec)
        # Ingress verifies its worker against a separate, unrotated hierarchy.
        home = drill.make_private_dir(root / "in")
        cert, key = install(home, old)
        routes = start_routes(stack, home, port, worker.root, [spec])
        proc, port = launch_ingress_process(stack, binary, home, cert, [spec], routes, tls_key=key)
        rotate(sdk, Listener("Harbor ingress", proc, port, cert, key), token, old, new, trust, clients, chain_crls)

    token = os.urandom(32).hex()
    with ExitStack() as stack:
        spec = drill.build_project_spec(PROJECT, token, economy_bytes=32 << 20)
        live = Listener("Harbor worker", *serve(stack, "rotating", old, spec))
        rotate_worker(binary, sdk, root, live, token, spec, worker, old, new,
                      dict(trust, expired=new.expired_root))
    observe_worker_alerts(binary, sdk, root, spec, token, worker, old, new, trust)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openssl", type=Path, default=Path("/opt/homebrew/bin/openssl"),
                        help="path to an OpenSSL executable with ML-DSA-65")
    parser.add_argument("--node", type=Path, help="also exercise the Node SDK on direct and ingress")
    parser.add_argument("--rust-client", type=Path, help="also run the tls_identity_client example")
    args = parser.parse_args()
    clients = []
    if args.node:
        clients.append(("Node SDK", [args.node.resolve(strict=True),
                                     Path(__file__).with_name("tls_identity_node.mjs")]))
    if args.rust_client:
        clients.append(("Rust client", [args.rust_client.resolve(strict=True)]))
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
        probe(binary, drill.load_sdk(pilot.ROOT), openssl, Path(scratch).resolve(), clients)
    print("PASSED direct, Harbor ingress and Harbor worker chain rotation")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"ERROR {error}: {(error.stderr or '').strip()}")

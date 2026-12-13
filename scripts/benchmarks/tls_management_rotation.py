#!/usr/bin/env python3.15
"""Rotate both ML-DSA-65 roots of a live key-api-tls management gateway.

Run with Python 3.15 and EMDA_SERVER set to an existing build. The gateway's
server identity and its client CA use separate root -> intermediate -> leaf
hierarchies. Both rotate by SIGHUP through overlapping trust, on loopback with
disposable keys and data. Any unexpected outcome, including missing ML-DSA-65
support, fails the run.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tls_chain_rotation as rotation  # noqa: E402

pilot, drill = rotation.pilot, rotation.drill
bundle, publish = rotation.bundle, rotation.publish
BAD_SIGNATURE, UNKNOWN_ISSUER = rotation.BAD_SIGNATURE, rotation.UNKNOWN_ISSUER
# The gateway's alerts for the two path faults match those ingress sends a worker.
CLIENT_ALERTS = rotation.WORKER_ALERTS
FAR_FUTURE = 4102444800


def issue_client_chain(openssl, directory, name):
    """Return a clientAuth chain and the serverAuth leaf of the same intermediate."""
    server = rotation.issue_chain(openssl, directory, name)
    config = directory / "client.cnf"
    config.write_text(rotation.CHAIN_CONFIG.format(skid="hash").replace("serverAuth", "clientAuth"),
                      encoding="ascii")
    cert, key, csr = (directory / f"client.{kind}" for kind in ("pem", "key", "csr"))
    pilot.run(openssl, "genpkey", *pilot.ML_DSA, "-out", key)
    pilot.run(openssl, "req", "-new", "-key", key, "-out", csr, "-config", config,
              "-subj", f"/CN=Management rotation {name} client")
    pilot.run(openssl, "x509", "-req", "-in", csr, "-CA", server.intermediate,
              "-CAkey", server.intermediate.with_suffix(".key"), "-out", cert,
              "-extfile", config, "-extensions", "leaf", "-days", "1")
    pilot.run(openssl, "verify", "-x509_strict", "-check_ss_sig", "-CAfile", server.root,
              "-no-CApath", "-no-CAstore", "-untrusted", server.intermediate,
              "-purpose", "sslclient", cert)
    return replace(server, leaf=cert, key=key), server


def expect_alert(operation, alert):
    try:
        operation()
    except ssl.SSLError as error:
        # OpenSSL 3.5 and 4.x spell the older alert names differently.
        if (error.reason or "").replace("SSLV3_ALERT_", "TLS_ALERT_") != alert:
            raise
    else:
        raise RuntimeError(f"Gateway accepted a client, expected {alert}")


def expect_untrusted(operation, code):
    try:
        operation()
    except ssl.SSLCertVerificationError as error:
        if error.verify_code != code:
            raise
    else:
        raise RuntimeError(f"Client accepted the gateway, expected verification error {code}")


class Manager:
    """A management caller. Every connection carries at most one request."""

    def __init__(self, port, token, scratch):
        self.port, self.token, self.scratch = port, token, scratch

    @contextmanager
    def connect(self, trust, client, certs=None):
        context = pilot.tls_context(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=trust)
        if client:
            path = self.scratch / "presented.pem"
            path.write_bytes(bundle(*(certs or (client.leaf, client.intermediate))))
            context.load_cert_chain(path, client.key)
        with (socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock,
              context.wrap_socket(sock, server_hostname="localhost") as stream):
            yield stream

    def exchange(self, stream, server, operation, *, token=None, project="alpha"):
        """Check the negotiated identities, then send one authenticated request."""
        details = pilot.tls_details(stream, rotation.SIGALG)
        if stream.client_sigalg() != rotation.SIGALG:
            raise RuntimeError(f"Unexpected client signature: {stream.client_sigalg()}")
        if (stream.get_unverified_chain() != server.ders()[:2]
                or stream.get_verified_chain() != server.ders()):
            raise RuntimeError("Gateway presented an unexpected certificate chain")
        body = json.dumps(dict(account="operator", token=token or self.token, project=project,
                               operation=operation)).encode()
        stream.sendall(len(body).to_bytes(4, "big") + body)
        with stream.makefile("rb") as incoming:
            header = incoming.read(4)
            size = int.from_bytes(header, "big")
            if len(header) != 4 or not 0 < size <= 1 << 20:
                raise RuntimeError("Invalid management response frame")
            response = incoming.read(size)
            if len(response) != size:
                raise RuntimeError("Truncated management response")
        return json.loads(response), details

    def call(self, trust, server, client, operation, **options):
        with self.connect(trust, client) as stream:
            return self.exchange(stream, server, operation, **options)

    def greet(self, trust, client, certs=None):
        """Wait for the alert. TLS 1.3 refuses a client after its handshake returns."""
        with self.connect(trust, client, certs) as stream:
            stream.recv(1)


def check_list(response, ids):
    if response.get("ok") is not True or [entry["id"] for entry in response["result"]] != ids:
        raise RuntimeError("Unexpected management key list")


class Gateway:
    """Disposable authority files and the live paths a gateway pins at startup."""

    def __init__(self, binary, root, server, client_ca):
        self.binary, self.root = binary, drill.make_private_dir(root)
        self.cert, self.key = rotation.install(root, server)
        self.client_ca = root / "client-ca.pem"
        publish(self.client_ca, client_ca)
        self.accounts, self.policy, self.config = (
            root / name for name in ("accounts.json", "policy.json", "gateway.json"))
        specs = [drill.build_project_spec(name, os.urandom(32).hex()) for name in ("alpha", "beta")]
        for spec in specs:
            del spec["credentials"]
        self.server_config = drill.write_server_config(
            root / "server.json", data_root=drill.make_private_dir(root / "data"),
            tls_cert=self.cert, tls_key=self.key, projects=specs)
        self.save(self.server_config, dict(json.loads(self.server_config.read_text()),
                                           credentials_file=str(self.policy)))
        self.save(self.policy, {"projects": [dict(id=spec["id"], credentials=[]) for spec in specs]})
        self.save(self.accounts, {"accounts": []})
        self.save(self.config, dict(bind="127.0.0.1:0", tls_cert=self.cert.name, tls_key=self.key.name,
                                    client_ca=self.client_ca.name, max_connections=8, timeout_ms=10000))
        self.command = [binary, "key-api-tls", self.server_config, self.accounts, self.policy, self.config]

    @staticmethod
    def save(path, value):
        publish(path, json.dumps(value).encode())

    def issue_account(self):
        grants = self.root / "grants.json"
        self.save(grants, {"alpha": "manage_read"})
        return pilot.run(self.binary, "key-accounts", self.server_config, self.accounts,
                         "issue", "operator", str(FAR_FUTURE), grants)

    def start(self, stack):
        self.proc = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, umask=0o077)
        stack.callback(drill.stop_server, self.proc, "management")
        return drill.wait_ready_port(self.proc)

    def reload(self, *, success=True):
        pilot.reload_gateway(self.proc, success=success)


def probe(binary, openssl, root):
    old, new = (rotation.issue_chain(openssl, root / name, name) for name in ("old", "new"))
    (old_client, wrong_purpose), (new_client, _) = (
        issue_client_chain(openssl, root / f"{name}-client", f"{name}-client") for name in ("old", "new"))
    print("PASSED ML-DSA-65 root -> intermediate -> leaf: 2 server and 2 client hierarchies, "
          "OpenSSL strict verification")
    trust = {"old": old.root, "new": new.root, "overlap": root / "overlap.pem"}
    publish(trust["overlap"], bundle(old.root, new.root))
    client_trust = {"old": bundle(old_client.root), "new": bundle(new_client.root),
                    "overlap": bundle(old_client.root, new_client.root)}

    gateway = Gateway(binary, root / "gateway", old, client_trust["old"])
    manager = Manager(0, gateway.issue_account(), root)
    keys = []

    def accept(name, server, client):
        response, details = manager.call(trust[name], server, client, {"op": "list"})
        check_list(response, keys)
        return details

    def refuse_server(name, client, code=UNKNOWN_ISSUER):
        expect_untrusted(lambda: manager.greet(trust[name], client), code)

    def refuse_client(client, alert=CLIENT_ALERTS[UNKNOWN_ISSUER], certs=None):
        expect_alert(lambda: manager.greet(trust["overlap"], client, certs), alert)

    def refuse_broken_clients(stage, client, other, server):
        for case, certs, code in (*rotation.broken_paths(client, other), *rotation.expired_paths(client)):
            refuse_client(client, CLIENT_ALERTS[code], certs)
            print(f"REJECTED {stage} client {case} (expected): {CLIENT_ALERTS[code]}")
        accept("overlap", server, client)

    def refuse_broken_servers(server, other, client, names):
        for case, certs, code in (*rotation.broken_paths(server, other), *rotation.expired_paths(server)):
            publish(gateway.cert, bundle(*certs))
            gateway.reload()
            for name in names:
                refuse_server(name, client, code)
            publish(gateway.cert, bundle(server.leaf, server.intermediate))
            gateway.reload()
            accept(names[0], server, client)
            print(f"REJECTED gateway {case} (expected): {code}; "
                  "reload accepted it, repaired chain lists")

    def retained(case):
        gateway.reload(success=False)
        accept("old", old, old_client)
        refuse_server("new", old_client)
        refuse_client(new_client)
        print(f"PASSED {case}: reload failed, old server identity and old client CA both retained")

    with ExitStack() as stack:
        manager.port = gateway.start(stack)
        details = accept("old", old, old_client)
        accept("overlap", old, old_client)
        refuse_server("new", old_client)
        refuse_client(new_client)
        pilot.reject_downgrade("management old chain", manager.port, trust["old"])
        print(f"PASSED old identities: {details}, client_sigalg={rotation.SIGALG}; "
              f"new-only server trust refused ({UNKNOWN_ISSUER}), new client refused")

        trust["expired"] = old.expired_root
        refuse_server("expired", old_client, rotation.EXPIRED)
        print("REJECTED expired management server root by OpenSSL")
        publish(gateway.client_ca, bundle(old_client.expired_root))
        retained("expired client root")
        publish(gateway.client_ca, bundle(old_client.root, new_client.expired_root))
        retained("expired overlap client root")
        publish(gateway.client_ca, client_trust["old"])
        gateway.reload()
        accept("old", old, old_client)

        # A certificate alone grants nothing. One issued key then tracks state.
        for error, operation, options in (
            ("unauthorized", {"op": "list"}, dict(token=os.urandom(32).hex())),
            ("forbidden", {"op": "list"}, dict(project="beta")),
            ("forbidden", dict(op="issue", id="writer", role="write",
                               expires_unix_seconds=FAR_FUTURE - 1), {}),
        ):
            response, _ = manager.call(trust["old"], old, old_client, operation, **options)
            if response != {"ok": False, "error": error}:
                raise RuntimeError(f"Unexpected management outcome, expected {error}")
        response, _ = manager.call(trust["old"], old, old_client, dict(
            op="issue", id="reader", role="read", expires_unix_seconds=FAR_FUTURE - 1))
        if response.get("ok") is not True:
            raise RuntimeError("Management key issue failed")
        keys.append("reader")
        accept("old", old, old_client)
        print("PASSED authenticated issue and list; bad token, ungranted project and role refused")

        refuse_client(None, "TLSV13_ALERT_CERTIFICATE_REQUIRED")
        refuse_client(wrong_purpose, "TLS_ALERT_UNSUPPORTED_CERTIFICATE")
        print("REJECTED missing client certificate and serverAuth-only client leaf (expected)")
        refuse_broken_clients("old client CA, old", old_client, new_client, old)
        refuse_broken_servers(old, new, old_client, ("old", "overlap"))

        # Each failed reload also stages a valid change that must stay inert.
        publish(gateway.client_ca, client_trust["overlap"])
        publish(gateway.cert, bundle(new.leaf, new.intermediate))
        retained("mismatched key")
        publish(gateway.key, new.key.read_bytes())
        publish(gateway.client_ca, b"")
        retained("empty client CA")
        publish(gateway.client_ca, client_trust["overlap"][:-200])
        retained("truncated client CA")

        rotation.install(gateway.root, old)
        publish(gateway.client_ca, client_trust["overlap"])
        with manager.connect(trust["old"], old_client) as admitted:
            gateway.reload()
            for client in (old_client, new_client):
                accept("old", old, client)
            check_list(manager.exchange(admitted, old, {"op": "list"})[0], keys)
        refuse_broken_clients("overlap client CA, old", old_client, new_client, old)
        refuse_broken_clients("overlap client CA, new", new_client, old_client, old)
        print("PASSED client CA overlap: old and new clients list, server identity unchanged")

        rotation.install(gateway.root, new)
        with manager.connect(trust["old"], old_client) as admitted:
            gateway.reload()
            for client in (old_client, new_client):
                details = accept("overlap", new, client)
            accept("new", new, new_client)
            refuse_server("old", new_client)
            check_list(manager.exchange(admitted, old, {"op": "list"})[0], keys)
        pilot.reject_downgrade("management new chain", manager.port, trust["new"])
        print(f"PASSED server identity rotated: {details}; overlap and new-only trust list, "
              f"retired server root refused ({UNKNOWN_ISSUER}), admitted connection kept its old identity")
        refuse_broken_servers(new, old, new_client, ("new", "overlap"))

        publish(gateway.client_ca, client_trust["new"])
        with manager.connect(trust["new"], old_client) as admitted:
            gateway.reload()
            accept("new", new, new_client)
            refuse_client(old_client)
            check_list(manager.exchange(admitted, new, {"op": "list"})[0], keys)
        refuse_broken_clients("new client CA, new", new_client, old_client, new)
        print("PASSED client CA retirement: new client lists, retired client root refused, "
              "admitted old client finished one request")

    with ExitStack() as stack:
        manager.port = gateway.start(stack)
        accept("new", new, new_client)
        refuse_server("old", new_client)
        refuse_client(old_client)
        response, _ = manager.call(trust["new"], new, new_client, dict(op="revoke", id="reader"))
        if response != {"ok": True, "result": None}:
            raise RuntimeError("Management key revoke failed")
        keys.clear()
        accept("new", new, new_client)
        print("PASSED restart on rotated files: key survived, new client revoked it, old roots refused")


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
    with tempfile.TemporaryDirectory(prefix="emda-management-") as scratch:
        probe(binary, openssl, Path(scratch).resolve())
    print("PASSED management server and client root rotation")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"ERROR {error}: {error.stderr.strip()}")

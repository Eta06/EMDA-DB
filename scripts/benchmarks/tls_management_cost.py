#!/usr/bin/env python3.15
"""Compare P-256 and ML-DSA-65 identities on the key-api-tls management gateway.

Run with Python 3.15 and EMDA_SERVER set to an existing build. Four gateways
stay live on loopback: P-256, ML-DSA-65, ML-DSA-65, P-256. Each has its own
fresh root -> intermediate -> leaf chains for the server and for the client.
Every round opens one mTLS connection to each gateway in that order, checks
both identities and performs one authenticated key list. JSON goes to stdout.
Any unexpected outcome fails the run.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import ssl
import statistics
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tls_management_rotation as management  # noqa: E402

rotation, pilot, drill = management.rotation, management.pilot, management.drill
P256, ML_DSA = "ecdsa_secp256r1_sha256", "mldsa65"
ORDER = (P256, ML_DSA, ML_DSA, P256)
# Key arguments, then the exact algorithm lines of every certificate in a chain.
IDENTITIES = {
    P256: (pilot.P256, "Signature Algorithm: ecdsa-with-SHA256", "ASN1 OID: prime256v1"),
    ML_DSA: (pilot.ML_DSA, "Signature Algorithm: ML-DSA-65", "Public Key Algorithm: ML-DSA-65"),
}


def issue_chain(openssl, directory, sigalg, purpose):
    """Issue one chain the same way for both algorithms, so only they differ."""
    key_args, signature, public_key = IDENTITIES[sigalg]
    drill.make_private_dir(directory)
    config = directory / "chain.cnf"
    config.write_text(rotation.CHAIN_CONFIG.format(skid="hash").replace("serverAuth", f"{purpose}Auth"),
                      encoding="ascii")
    root, root_key = pilot.issue_root(openssl, config, directory / "root", key_args)

    def issue(section, issuer, issuer_key):
        cert, key, csr = (directory / f"{section}.{kind}" for kind in ("pem", "key", "csr"))
        pilot.run(openssl, "genpkey", *key_args, "-out", key)
        pilot.run(openssl, "req", "-new", "-key", key, "-out", csr, "-config", config,
                  "-subj", f"/CN=Management cost {section}")
        pilot.run(openssl, "x509", "-req", "-in", csr, "-CA", issuer, "-CAkey", issuer_key,
                  "-out", cert, "-extfile", config, "-extensions", section, "-days", "1")
        return cert, key

    intermediate, intermediate_key = issue("intermediate", root, root_key)
    leaf, key = issue("leaf", intermediate, intermediate_key)
    for cert in (root, intermediate, leaf):
        text = pilot.run(openssl, "x509", "-in", cert, "-noout", "-text")
        if text.count(signature) != 2 or text.count(public_key) != 1:
            raise RuntimeError(f"{cert.name} is not entirely {sigalg}")
    pilot.run(openssl, "verify", "-x509_strict", "-check_ss_sig", "-CAfile", root,
              "-no-CApath", "-no-CAstore", "-untrusted", intermediate,
              "-purpose", f"ssl{purpose}", "-verify_hostname", "localhost", leaf)
    return rotation.Chain(root, intermediate, leaf, key, lookalike=None)


class Wire:
    """TLS over memory BIOs, which exposes the exact TLS record bytes on the socket."""

    def __init__(self, context, sock):
        self.sock, self.sent, self.received = sock, 0, 0
        self.incoming, self.outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.tls = context.wrap_bio(self.incoming, self.outgoing, server_hostname="localhost")

    def flush(self):
        if flight := self.outgoing.read():
            self.sock.sendall(flight)
            self.sent += len(flight)

    def drive(self, operation, *args):
        while True:
            try:
                result = operation(*args)
            except ssl.SSLWantReadError:
                self.flush()
                if not (data := self.sock.recv(65536)):
                    raise RuntimeError("Gateway closed the connection early") from None
                self.received += self.incoming.write(data)
            else:
                self.flush()
                return result

    def read_exact(self, size):
        data = b""
        while len(data) < size:
            if not (chunk := self.drive(self.tls.read, size - len(data))):
                raise RuntimeError("Truncated management response")
            data += chunk
        return data


class Cell:
    """One live gateway, its two fresh chains and its measurements."""

    def __init__(self, stack, binary, openssl, root, index, sigalg):
        home = drill.make_private_dir(root / str(index))
        self.sigalg, self.samples = sigalg, []
        self.server, client = (issue_chain(openssl, home / purpose, sigalg, purpose)
                               for purpose in ("server", "client"))
        self.client_ders = client.ders()
        self.gateway = management.Gateway(binary, home / "gateway", self.server,
                                          rotation.bundle(client.root))
        self.token = self.gateway.issue_account()
        presented = home / "presented.pem"
        presented.write_bytes(rotation.bundle(client.leaf, client.intermediate))
        self.context = pilot.tls_context(ssl.PROTOCOL_TLS_CLIENT)
        self.context.load_verify_locations(cafile=self.server.root)
        self.context.load_cert_chain(presented, client.key)
        self.port = self.gateway.start(stack)
        self.ready_hwm = self.peak_rss()
        # The first connection warms the process and seeds the key every list must return.
        response, self.first = self.call(dict(op="issue", id="reader", role="read",
                                              expires_unix_seconds=management.FAR_FUTURE - 1))
        if response.get("ok") is not True:
            raise RuntimeError("Management key issue failed")
        response, _ = self.call({"op": "list"}, token=os.urandom(32).hex())
        if response != {"ok": False, "error": "unauthorized"}:
            raise RuntimeError("Gateway accepted an unknown management token")

    def peak_rss(self):
        """Return VmHWM in bytes. Only Linux has it, and there it is required."""
        if sys.platform != "linux":
            return None
        status = Path(f"/proc/{self.gateway.proc.pid}/status").read_text(encoding="ascii")
        (value, unit), = (line.split()[1:] for line in status.splitlines() if line.startswith("VmHWM:"))
        if unit != "kB":
            raise RuntimeError(f"Unexpected VmHWM unit: {unit}")
        return int(value) * 1024

    def call(self, operation, token=None):
        body = json.dumps(dict(account="operator", token=token or self.token, project="alpha",
                               operation=operation)).encode()
        with socket.socket() as sock:
            sock.settimeout(10)
            # Otherwise Nagle can hold the request behind the client's last flight.
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            wire = Wire(self.context, sock)
            start = time.perf_counter_ns()
            sock.connect(("127.0.0.1", self.port))
            connected = time.perf_counter_ns()
            wire.drive(wire.tls.do_handshake)
            ready = time.perf_counter_ns()
            # The gateway sends no tickets, so nothing may follow its handshake flight yet.
            sent, received, early = wire.sent, wire.received, wire.incoming.pending
            wire.drive(wire.tls.write, len(body).to_bytes(4, "big") + body)
            size = int.from_bytes(wire.read_exact(4), "big")
            if not 0 < size <= 1 << 20:
                raise RuntimeError("Invalid management response frame")
            reply = wire.read_exact(size)
            done = time.perf_counter_ns()
            pilot.tls_details(wire.tls, self.sigalg)
            if wire.tls.client_sigalg() != self.sigalg or wire.tls.session_reused or early:
                raise RuntimeError("Not one full handshake with the expected client signature")
            if (wire.tls.get_unverified_chain() != self.server.ders()[:2]
                    or wire.tls.get_verified_chain() != self.server.ders()):
                raise RuntimeError("Gateway presented an unexpected certificate chain")
            while sock.recv(65536):
                pass  # Let this gateway finish before the next one is timed.
        return json.loads(reply), dict(
            client_to_server_bytes=sent, server_to_client_bytes=received,
            tcp_connect_us=(connected - start) / 1000, handshake_us=(ready - connected) / 1000,
            request_us=(done - ready) / 1000, total_us=(done - start) / 1000)

    def sample(self):
        response, measured = self.call({"op": "list"})
        management.check_list(response, ["reader"])
        self.samples.append(measured)

    def report(self):
        return dict(
            signature=self.sigalg,
            certificate_der_bytes={side: dict(zip(("leaf", "intermediate", "root"), map(len, ders)))
                                   for side, ders in (("server", self.server.ders()),
                                                      ("client", self.client_ders))},
            server_vmhwm_ready_bytes=self.ready_hwm, server_vmhwm_bytes=self.peak_rss(),
            first_connection=self.first, samples=self.samples)


def summarize(gateways):
    samples = [sample for gateway in gateways for sample in gateway["samples"]]
    return dict(
        reads=len(samples),
        **{name: dict(median=statistics.median(values), min=min(values), max=max(values))
           for name in samples[0] for values in [[sample[name] for sample in samples]]},
        **{name: [gateway[name] for gateway in gateways]
           for name in ("server_vmhwm_ready_bytes", "server_vmhwm_bytes")})


def identify(path, version):
    with path.open("rb") as source:
        return dict(version=version, sha256=hashlib.file_digest(source, "sha256").hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openssl", type=Path, default=Path("/opt/homebrew/bin/openssl"),
                        help="path to an OpenSSL executable with ML-DSA-65")
    parser.add_argument("--samples", type=int, default=16, help="measured reads per gateway")
    args = parser.parse_args()
    if not 1 <= args.samples <= 1024:
        parser.error("samples must be in 1..1024")
    openssl = args.openssl.resolve(strict=True)
    supported, note = drill.check_hybrid_tls_support()
    if not supported:
        raise RuntimeError(f"UNAVAILABLE Python hybrid TLS control: {note}")
    binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
    identities = dict(
        server=identify(binary, pilot.run(binary, "--version")),
        openssl=identify(openssl, pilot.run(openssl, "version")),
        python=identify(Path(sys.executable).resolve(), f"{platform.python_version()} / {ssl.OPENSSL_VERSION}"),
        scripts={Path(module).name: identify(Path(module), None)["sha256"] for module in (
            __file__, management.__file__, rotation.__file__, pilot.__file__, drill.__file__)})
    with tempfile.TemporaryDirectory(prefix="emda-management-cost-") as scratch, ExitStack() as stack:
        cells = [Cell(stack, binary, openssl, Path(scratch).resolve(), index, sigalg)
                 for index, sigalg in enumerate(ORDER)]
        for _ in range(args.samples):
            for cell in cells:
                cell.sample()
        gateways = [cell.report() for cell in cells]
    print(json.dumps(dict(
        platform=platform.platform(), tools=identities, samples_per_gateway=args.samples,
        tls=f"TLSv1.3 {drill.REQUIRED_TLS_GROUP} {drill.REQUIRED_TLS_CIPHER}",
        handshake_bytes="TLS records until the client handshake completes, without TCP/IP headers",
        latency="request_us includes the gateway's check of the client chain and signature",
        summary={sigalg: summarize([gateway for gateway in gateways if gateway["signature"] == sigalg])
                 for sigalg in (P256, ML_DSA)},
        gateways=gateways), indent=2))


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"ERROR {error}: {error.stderr.strip()}")

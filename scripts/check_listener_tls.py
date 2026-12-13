#!/usr/bin/env python3.15
"""Check staged listener files against each client trust policy without publishing them."""

import argparse
import hashlib
from pathlib import Path
import ssl
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import publish_crl  # noqa: E402
from scripts.benchmarks import tls_identity_pilot as pilot  # noqa: E402


def check(chain, key, hostname, roots, crls=()):
    _, verified = verify_listener(chain, key, hostname, roots, crls)
    print_verified(hostname, verified)


def verify_listener(chain, key, hostname, roots, crls=()):
    """Return the loaded identity so follow-up checks never reopen its files."""
    if not crls:
        return check_bundles(chain, key, hostname, roots, None)
    # OpenSSL cafile also accepts trust anchors. Never let a CRL input
    # extend a cohort's trust, or reopen mutable inputs after validation.
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / "issuers.pem"
        with snapshot.open("xb") as output:
            for path in crls:
                raw = publish_crl.read_regular_file(path, publish_crl.MAX_PEM_INPUT_BYTES)
                for kind, pem in publish_crl.split_pem_blocks(raw, str(path)):
                    if kind != "X509 CRL":
                        raise ValueError(f"{path}: expected only X509 CRL blocks")
                    output.write(pem)
        return check_bundles(chain, key, hostname, roots, snapshot)


def check_bundles(chain, key, hostname, roots, snapshot):
    for path in (chain, key, *roots):
        if not path.is_file():
            raise ValueError(f"expected a regular file: {path}")
    server = pilot.tls_context(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(chain, key, password=lambda: b"")
    verified = []
    for root in roots:
        # Separate contexts prevent one cohort's trust from masking another's failure.
        client, _, _ = pilot.handshake(server, root, hostname, chain_crls=snapshot)
        # OpenSSL may reorder or ignore certificates, or fill a missing
        # intermediate from the client's bundle. Require the actual wire
        # chain to be the selected path, with only the final anchor optional.
        presented = client.get_unverified_chain()
        path = client.get_verified_chain()
        if not presented or presented not in (path, path[:-1]):
            raise ValueError(f"{root}: presented chain differs from verified path")
        # Inspect the exact CA store loaded for the handshake. A successful
        # path can bypass an expired or future root in an overlap bundle.
        anchors = client.context.get_ca_certs()
        if not anchors:
            raise ValueError(f"{root}: no loaded CA certificates")
        now = time.time()
        for index, anchor in enumerate(anchors, 1):
            if now < ssl.cert_time_to_seconds(anchor["notBefore"]):
                raise ValueError(f"{root}: CA {index} is not valid yet")
            if now >= ssl.cert_time_to_seconds(anchor["notAfter"]):
                raise ValueError(f"{root}: expired CA {index}")
        verified.append((root, hashlib.sha256(client.getpeercert(binary_form=True)).hexdigest()))
    return server, verified


def print_verified(hostname, verified):
    for root, fingerprint in verified:
        print(f"Verified {hostname} with {root}: leaf_sha256={fingerprint}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--ca", action="append", required=True, type=Path,
                        help="repeat for each independent client trust bundle")
    parser.add_argument("--crl", action="append", default=[], type=Path,
                        help="PEM CRLs for the entire chain, repeatable across issuers")
    args = parser.parse_args()
    try:
        supported, reason = pilot.drill.check_hybrid_tls_support()
        if not supported:
            raise RuntimeError(reason)
        check(args.chain, args.key, args.hostname, args.ca, args.crl)
    except (OSError, ValueError, RuntimeError, AttributeError) as error:
        parser.exit(1, f"TLS preflight failed: {error}\n")


if __name__ == "__main__":
    main()

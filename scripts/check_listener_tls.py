#!/usr/bin/env python3.15
"""Check staged listener files against each client trust policy without publishing them."""

import argparse
import hashlib
from pathlib import Path
import ssl
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.benchmarks import tls_identity_pilot as pilot  # noqa: E402


def check(chain, key, hostname, roots):
    for path in (chain, key, *roots):
        if not path.is_file():
            raise ValueError(f"expected a regular file: {path}")
    server = pilot.tls_context(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(chain, key, password=lambda: b"")
    for root in roots:
        # Separate contexts prevent one cohort's trust from masking another's failure.
        client, _, _ = pilot.handshake(server, root, hostname)
        fingerprint = hashlib.sha256(client.getpeercert(binary_form=True)).hexdigest()
        print(f"Verified {hostname} with {root}: leaf_sha256={fingerprint}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--ca", action="append", required=True, type=Path,
                        help="repeat for each independent client trust bundle")
    args = parser.parse_args()
    try:
        supported, reason = pilot.drill.check_hybrid_tls_support()
        if not supported:
            raise RuntimeError(reason)
        check(args.chain, args.key, args.hostname, args.ca)
    except (OSError, ValueError, RuntimeError, AttributeError) as error:
        parser.exit(1, f"TLS preflight failed: {error}\n")


if __name__ == "__main__":
    main()

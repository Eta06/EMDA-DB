#!/usr/bin/env python3.15
"""Check every CA in staged PEM bundles, including unused overlap roots."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import publish_crl as crl  # noqa: E402


def check(paths, openssl, min_validity_seconds):
    bundles = [(path, crl.load_ca_certs(openssl, path)) for path in paths]
    now = datetime.now(timezone.utc)
    for path, certs in bundles:
        if not certs:
            raise ValueError(f"{path}: empty trust bundle")
        for cert in certs:
            label = f"{path} sha256={cert.sha256}"
            if not cert.is_ca:
                raise ValueError(f"{label}: missing CA basic constraint")
            if now < cert.not_before:
                raise ValueError(f"{label}: not valid until {cert.not_before.isoformat()}")
            if (cert.not_after - now).total_seconds() <= min_validity_seconds:
                raise ValueError(f"{label}: expired or expires too soon at {cert.not_after.isoformat()}")
    for path, certs in bundles:
        for cert in certs:
            print(f"{path} sha256={cert.sha256} expires={cert.not_after.isoformat()}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundles", type=Path, nargs="+")
    parser.add_argument("--min-validity-seconds", type=int, default=0)
    parser.add_argument("--openssl")
    args = parser.parse_args()
    if args.min_validity_seconds < 0:
        parser.error("minimum validity must be nonnegative")
    try:
        check(args.bundles, args.openssl or crl.default_openssl(), args.min_validity_seconds)
    except (crl.PublishError, ValueError, OSError) as error:
        parser.exit(1, f"Trust date check failed: {error}\\n")


if __name__ == "__main__":
    main()

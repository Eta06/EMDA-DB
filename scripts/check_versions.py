#!/usr/bin/env python3
"""Check release metadata against Cargo.toml without building or fetching packages."""

import argparse
import json
from pathlib import Path
import plistlib
import sys
import tomllib
from xml.parsers.expat import ExpatError

from release_notes import validate_tag

ROOT = Path(__file__).resolve().parents[1]


def lock_version(data: bytes) -> str:
    packages = tomllib.loads(data.decode())["package"]
    versions = [pkg["version"] for pkg in packages if pkg["name"] == "database-engine"]
    if len(versions) != 1:
        raise ValueError("expected exactly one database-engine package")
    return versions[0]


def check_versions(root: Path) -> list[str]:
    manifest = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))
    version = validate_tag("v" + manifest["package"]["version"])
    # Finder's short version is numeric, including for prerelease builds.
    checks = (
        ("Cargo.lock", version, lock_version),
        ("fuzz/Cargo.lock", version, lock_version),
        ("sdk/python/pyproject.toml", version, lambda data: tomllib.loads(data.decode())["project"]["version"]),
        ("sdk/node/package.json", version, lambda data: json.loads(data)["version"]),
        ("apps/lens/Info.plist", version.partition("-")[0], lambda data: plistlib.loads(data)["CFBundleShortVersionString"]),
    )
    errors = []
    for name, expected, read_version in checks:
        try:
            actual = read_version((root / name).read_bytes())
            if actual != expected:
                errors.append(f"{name}: expected {expected} from Cargo.toml, found {actual!r}")
        except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException, ExpatError) as error:
            errors.append(f"{name}: {error}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        errors = check_versions(args.root)
    except (OSError, ValueError, KeyError, TypeError) as error:
        errors = [f"Cargo.toml: {error}"]
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())

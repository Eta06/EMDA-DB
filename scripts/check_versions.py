#!/usr/bin/env python3
"""Check release metadata against Cargo.toml without building or fetching packages."""

import argparse
import json
from pathlib import Path
import plistlib
import re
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


ACCEPTANCE = {"contracts", "durability", "cryptography", "distribution", "upgrade", "production"}


def check_acceptance(root: Path, *, require_closed: bool = True) -> list[str]:
    """Catch an unfinished or accidentally deleted release checklist."""
    name = "docs/RELEASE_PLAN.md"
    try:
        lines = (root / name).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        return [f"{name}: {error}"]
    errors = []
    seen = set()
    for number, line in enumerate(lines, 1):
        item = re.fullmatch(r"\s*(?:[-*+]|[0-9]+[.)])\s+\[([ xX])\]\s+(.+)", line)
        if require_closed and item and item[1] == " ":
            label = item[2].partition("--> ")[2] or item[2]
            errors.append(f"{name}:{number}: open item {label}")
        if "acceptance:" not in line:
            continue
        marker = item and re.fullmatch(r"<!-- acceptance:([a-z-]+) --> +\S.*", item[2])
        if not marker or marker[1] not in ACCEPTANCE or marker[1] in seen:
            errors.append(f"{name}:{number}: malformed or duplicated acceptance item")
        else:
            seen.add(marker[1])
    for key in sorted(ACCEPTANCE - seen):
        errors.append(f"{name}: missing acceptance item {key}")
    return errors


def check_versions(root: Path, *, preview_acceptance: bool = False, qualification: bool = False) -> list[str]:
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
    base, _, suffix = version.partition("-")
    if preview_acceptance or (base == "1.0.0" and (not suffix or suffix.lower().startswith("rc"))):
        # Only an unpublished numbered RC build may collect evidence with open items.
        preparing = qualification and not preview_acceptance and re.fullmatch(r"rc\.[1-9][0-9]*", suffix)
        errors.extend(check_acceptance(root, require_closed=not preparing))
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--qualification", action="store_true",
                      help="allow open items for a non-publishing 1.0.0-rc.N build")
    mode.add_argument("--check-1-0", action="store_true",
                        help="preview open release-plan items before preparing 1.0.0")
    args = parser.parse_args()
    try:
        errors = check_versions(args.root, preview_acceptance=args.check_1_0, qualification=args.qualification)
    except (OSError, ValueError, KeyError, TypeError) as error:
        errors = [f"Cargo.toml: {error}"]
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())

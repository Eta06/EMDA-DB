"""Inventory release and tooling dependencies. Network access requires --query-osv."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import tarfile
import tomllib
import urllib.request

from package_linux_release import ROOT, release_crates, verify_details

OSV = "https://api.osv.dev/v1/querybatch"
CRATES = "registry+https://github.com/rust-lang/crates.io-index"
LOCKS = ("Cargo.lock", "fuzz/Cargo.lock", "apps/harbor/package-lock.json")
NOTICES = "apps/harbor/assets/LICENSES.txt"


def inventory(root, metadata):
    inputs = {path: (root / path).read_bytes() for path in (*LOCKS, NOTICES, "Cargo.toml")}
    rows = {}

    def add(eco, name, version, scope):
        if not re.fullmatch(r"(?:@[a-zA-Z0-9_.-]+/)?[a-zA-Z0-9_.-]+", name) or not re.fullmatch(
                r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?", version):
            raise ValueError(f"invalid registry coordinates in {scope}")
        rows.setdefault((eco, name, version), set()).add(scope)

    for path in LOCKS[:2]:
        packages = tomllib.loads(inputs[path].decode())["package"]
        for pkg in packages:
            if "source" not in pkg and pkg["name"] in ("database-engine", "database-engine-fuzz"):
                continue
            if pkg.get("source") != CRATES:
                raise ValueError(f"unexpected dependency source in {path}")
            add("crates.io", pkg["name"], pkg["version"], path)
    version = tomllib.loads(inputs["Cargo.toml"].decode())["package"]["version"]
    for crate in release_crates(metadata, version):
        key = "crates.io", crate["name"], crate["version"]
        if crate["source"] != CRATES or LOCKS[0] not in rows.get(key, ()):
            raise ValueError("Linux dependency absent from Cargo.lock")
        rows[key].add("linux-normal-or-build")

    lock = json.loads(inputs[LOCKS[2]])
    if lock["lockfileVersion"] != 3:
        raise ValueError("expected npm package-lock v3")
    for path, pkg in lock["packages"].items():
        if not path:
            continue
        name = pkg.get("name", path.split("node_modules/")[-1])
        if not pkg.get("resolved", "").startswith("https://registry.npmjs.org/"):
            parent, sep, _ = path.rpartition("/node_modules/")
            if not (sep and pkg.get("inBundle") is True and parent in lock["packages"]
                    and "resolved" not in pkg):
                raise ValueError("unexpected npm dependency source")
        add("npm", name, pkg["version"], LOCKS[2])
    for notice in inputs[NOTICES].decode().split("\n" + "-" * 72 + "\n\n"):
        name, version, _ = notice.splitlines()[0].split(" ", 2)
        key = "npm", name, version
        if key not in rows:
            raise ValueError("Harbor notice absent from package-lock.json")
        rows[key].add("harbor-notice")
    if not all(any(path in scopes for scopes in rows.values()) for path in LOCKS):
        raise ValueError("empty dependency inventory")
    return {
        "inputs_sha256": {path: hashlib.sha256(body).hexdigest() for path, body in inputs.items()},
        "packages": [dict(ecosystem=e, name=n, version=v, scopes=sorted(rows[e, n, v]))
                     for e, n, v in sorted(rows)],
    }


def bind_release(report, args):
    """Require identical Linux scope in the resolved graph and verified archive."""
    _, release = verify_details(args)
    reviewed = {(p["name"], p["version"]) for p in report["packages"]
                if p["ecosystem"] == "crates.io" and "linux-normal-or-build" in p["scopes"]}
    packaged = {(p["name"], p["version"]) for p in release["crates_io"]}
    if (reviewed != packaged or not reviewed
            or report["inputs_sha256"]["Cargo.lock"] != release["cargo_lock_sha256"]):
        raise ValueError("review and verified Linux inventory disagree")
    report["linux_release"] = release


def query(queries):
    request = urllib.request.Request(OSV, json.dumps({"queries": queries}).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=45) as response:
        return json.load(response)


def check(report):
    packages = report["packages"]
    matches = []
    for i in range(0, len(packages), 500):
        batch = packages[i:i+500]
        reply = query([dict(package=dict(ecosystem=p["ecosystem"], name=p["name"]),
                            version=p["version"]) for p in batch])
        if not isinstance(reply, dict) or set(reply) != {"results"} or not isinstance(reply["results"], list):
            raise ValueError("invalid OSV batch")
        for pkg, result in zip(batch, reply["results"], strict=True):
            # Never turn a partial page or an error object into a clean result.
            if not isinstance(result, dict) or set(result) - {"vulns"}:
                raise ValueError("unexpected or paginated OSV response")
            findings = result.get("vulns", [])
            if not isinstance(findings, list):
                raise ValueError("invalid OSV findings")
            for entry in findings:
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"].strip():
                    raise ValueError("invalid OSV identifier")
                matches.append(dict(**pkg, advisory=entry["id"]))
    report["osv"] = dict(endpoint=OSV, checked_at=datetime.now(timezone.utc).isoformat(),
                         checked=len(packages), matches=matches)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cargo-metadata", type=Path, required=True)
    parser.add_argument("--query-osv", action="store_true",
                        help="send public registry names, ecosystems and exact versions to OSV")
    parser.add_argument("--directory", type=Path, help="verify and bind Linux release artifacts")
    parser.add_argument("--tag")
    parser.add_argument("--commit")
    parser.add_argument("--source-date-epoch", type=int)
    args = parser.parse_args()
    release_args = (args.directory, args.tag, args.commit, args.source_date_epoch)
    if any(v is not None for v in release_args) and any(v is None for v in release_args):
        parser.error("provide --directory, --tag, --commit and --source-date-epoch together")
    try:
        report = inventory(ROOT, args.cargo_metadata)
        if args.directory is not None:
            args.root = ROOT
            bind_release(report, args)
        if args.query_osv:
            check(report)
    except (KeyError, ValueError, TypeError, OSError, IndexError, EOFError, tarfile.TarError) as exc:
        print(f"Dependency review incomplete: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(args.query_osv and bool(report["osv"]["matches"]))


if __name__ == "__main__":
    sys.exit(main())

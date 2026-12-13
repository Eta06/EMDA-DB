"""Inventory the public Sigstore chain only after gh verifies both release assets."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

REPO = "Eta06/EMDA-DB"
OPENSSL = os.environ.get("OPENSSL", "openssl")


def run(*args, data=None):
    return subprocess.check_output(args, input=data).decode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def decode(value):
    return base64.b64decode(value, validate=True)


def describe(der, path):
    path.write_text(run(OPENSSL, "x509", "-inform", "DER", data=der))
    text = run(OPENSSL, "x509", "-noout", "-text", "-in", path)
    def field(label):
        return re.search(r"^\s*" + label + r":\s*(.+)$", text, re.M)[1].strip()
    return dict(sha256=sha(der), key=field("Public Key Algorithm"),
                curve=field("ASN1 OID"), signature=field("Signature Algorithm"))


def inventory(result, roots, folder):
    material = result["attestation"]["bundle"]["verificationMaterial"]
    verified = result["verificationResult"]
    # Refuse a different timestamp model until we can report its signing chain.
    if verified["verifiedTimestamps"] == [] or material["timestampVerificationData"]:
        raise ValueError("expected public transparency log timestamps only")
    entry, = material["tlogEntries"]
    log_id = entry["logId"]["keyId"]
    (root, log), = [(r, t) for r in roots for t in r.get("tlogs", [])
                    if t["logId"]["keyId"] == log_id]
    if (any(t["type"] != "Tlog" or t["uri"] != log["baseUrl"]
            for t in verified["verifiedTimestamps"])
            or hashlib.sha256(decode(log["publicKey"]["rawBytes"])).digest() != decode(log_id)):
        raise ValueError("log identity mismatch")
    leaf = describe(decode(material["certificate"]["rawBytes"]), folder / "leaf")
    chains = []
    for ca in root["certificateAuthorities"]:
        certs = ca["certChain"]["certificates"]
        if len(certs) != 2:
            continue
        intermediate, anchor = [describe(decode(c["rawBytes"]), folder / name)
                                for c, name in zip(certs, ("issuer", "root"))]
        check = subprocess.run([OPENSSL, "verify", "-no-CApath", "-no-CAstore",
                                "-CAfile", folder / "root", "-untrusted", folder / "issuer",
                                "-attime", str(int(entry["integratedTime"])), folder / "leaf"],
                               capture_output=True)
        if check.returncode == 0:
            chains.append(dict(issuer=intermediate, root=anchor, ca=ca["uri"]))
    if len(chains) != 1:
        raise ValueError(f"expected one matching signer chain at integration time, found {len(chains)}")
    chain, = chains
    return dict(leaf=leaf, **chain, log=dict(uri=log["baseUrl"], key_id=log_id,
                key=log["publicKey"]["keyDetails"], hash=log["hashAlgorithm"],
                index=entry["logIndex"], integrated_time=entry["integratedTime"]))


def check_identity(command, results, folder):
    """Replay each verified bundle locally with one policy field changed at a time."""
    controls = {
        "--source-ref": ("refs/heads/emda-release-control", "SourceRepositoryRef"),
        "--source-digest": ("0" * 40, "SourceRepositoryDigest"),
        "--signer-digest": ("0" * 40, "BuildSignerDigest"),
        "--signer-workflow": (f"{REPO}/.github/workflows/ci.yml", None),
    }
    bundle = folder / "verified.json"
    evidence = []
    for result in results:
        bundle.write_text(json.dumps(result["attestation"]["bundle"]))
        good = [*command, "--bundle", bundle]
        before = json.loads(run(*good))
        if len(before) != 1 or before[0]["attestation"]["bundle"] != result["attestation"]["bundle"]:
            raise ValueError("offline verification did not reproduce the verified bundle")
        refused = {}
        for flag, (wrong, field) in controls.items():
            trial = good.copy()
            index = trial.index(flag) + 1
            expected, trial[index] = trial[index], wrong
            error = subprocess.run(trial, capture_output=True, text=True)
            # gh 2.103 reports a generic issuer error for a workflow mismatch.
            # Pin that diagnostic and bracket it with successful local controls.
            diagnostic = (f"Error: expected {field} to be {wrong}, got {expected}"
                          if field else 'Error: verifying with issuer "sigstore.dev"')
            if error.returncode != 1 or error.stdout.strip() or error.stderr.strip() != diagnostic:
                raise ValueError(f"unexpected identity control outcome for {flag}: "
                                 f"exit {error.returncode}, {error.stderr.strip()}")
            refused[flag] = dict(value=wrong, diagnostic=diagnostic)
        after = json.loads(run(*good))
        if len(after) != 1 or after[0]["attestation"]["bundle"] != result["attestation"]["bundle"]:
            raise ValueError("verified bundle changed after negative controls")
        evidence.append(dict(positive_replays=2, refused=refused))
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("version")
    parser.add_argument("commit", help="independently trusted full release commit")
    parser.add_argument("--check-identity", action="store_true",
                        help="also require wrong reference, digests and workflow to fail offline")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit) or not re.fullmatch(
            r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9a-zA-Z.-]+)?", args.version):
        parser.error("expected version without v and 40-character lowercase commit")
    tag = f"refs/tags/v{args.version}"
    openssl_version = run(OPENSSL, "version").strip()
    if not re.match(r"OpenSSL (?:[3-9]|[1-9][0-9]+)\.", openssl_version):
        parser.error("set OPENSSL to OpenSSL 3 or later for verify -no-CAstore")
    report = dict(commit=args.commit, tag=tag, gh=run("gh", "version").splitlines()[0],
                  openssl=openssl_version, assets={})
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        trust = run("gh", "attestation", "trusted-root")
        trust_path = folder / "roots.jsonl"
        trust_path.write_text(trust)
        roots = [json.loads(line) for line in trust.splitlines()]
        for name in (f"emda-db-{args.version}-x86_64-unknown-linux-gnu.tar.gz", "SHA256SUMS"):
            path = args.directory / name
            command = ["gh", "attestation", "verify", path, "--repo", REPO,
                "--source-ref", tag, "--source-digest", args.commit, "--signer-digest", args.commit,
                "--signer-workflow", f"{REPO}/.github/workflows/release.yml",
                "--deny-self-hosted-runners", "--predicate-type", "https://slsa.dev/provenance/v1",
                "--custom-trusted-root", trust_path, "--format", "json"]
            results = json.loads(run(*command))
            digest = sha(path.read_bytes())
            if not results:
                raise ValueError("no verified attestation")
            signers = []
            for result in results:
                subjects = result["verificationResult"]["statement"]["subject"]
                if [s["digest"]["sha256"] for s in subjects if s["name"] == name] != [digest]:
                    raise ValueError("signed subject mismatch")
                signers.append(inventory(result, roots, folder))
            report["assets"][name] = dict(sha256=digest, signers=signers)
            if args.check_identity:
                report["assets"][name]["identity_controls"] = check_identity(command, results, folder)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

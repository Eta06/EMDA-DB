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
    chain, = chains
    return dict(leaf=leaf, **chain, log=dict(uri=log["baseUrl"], key_id=log_id,
                key=log["publicKey"]["keyDetails"], hash=log["hashAlgorithm"],
                index=entry["logIndex"], integrated_time=entry["integratedTime"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("version")
    parser.add_argument("commit", help="independently trusted full release commit")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit) or not re.fullmatch(
            r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9a-zA-Z.-]+)?", args.version):
        parser.error("expected version without v and 40-character lowercase commit")
    tag = f"refs/tags/v{args.version}"
    report = dict(commit=args.commit, tag=tag, gh=run("gh", "version").splitlines()[0],
                  openssl=run(OPENSSL, "version").strip(), assets={})
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        trust = run("gh", "attestation", "trusted-root")
        trust_path = folder / "roots.jsonl"
        trust_path.write_text(trust)
        roots = [json.loads(line) for line in trust.splitlines()]
        for name in (f"emda-db-{args.version}-x86_64-unknown-linux-gnu.tar.gz", "SHA256SUMS"):
            path = args.directory / name
            results = json.loads(run("gh", "attestation", "verify", path, "--repo", REPO,
                "--source-ref", tag, "--source-digest", args.commit, "--signer-digest", args.commit,
                "--signer-workflow", f"{REPO}/.github/workflows/release.yml",
                "--deny-self-hosted-runners", "--predicate-type", "https://slsa.dev/provenance/v1",
                "--custom-trusted-root", trust_path, "--format", "json"))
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
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

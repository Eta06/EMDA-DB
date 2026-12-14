# Linux packaged TLS and SDK rehearsal

The three-level chain revocation probe passed for Node 24.19.0 and Rust
on Linux x86-64, directly and through Harbor ingress, for one-shot
requests and new sessions. This fills the Linux Node gap in the
[previous run](../2026-12-14-sdk-chain-crl/). Python, Node and Rust
used one extracted development server. The binary was built from
797f118d07044b05f60862a6b593ec5adc5e0fe9 and carries the development
tree's 0.9.0 version. This archive is unsigned and distinct from the
published v0.9.0 release. It was never uploaded.

The [package checks](package.log) verified the archive, its contents and
licenses, and matched the extracted binary byte for byte with the build.
The extracted server SHA-256 was
`04fb9fba39172c9ee11200a40a12ccabecc00479038310be4d6d93b222aa4fb6`.
Python 3.15.3 used OpenSSL 3.5.10. Node used OpenSSL 3.5.7.

## Results

The [run log](run.log) records the following checks, all inside one
network-isolated container with two CPUs and a shared 512 MiB limit.
There were no cgroup OOM events.

| Check | Result |
|---|---|
| Packaged TLS suites | 54 passed |
| Node SDK including live TLS | 31 passed |
| Python SDK including atomic batches on both profiles | 70 passed |
| Cross-SDK contracts, wire fixtures, frame parity and Node consumer | 15 passed |
| Direct, ingress, worker and management rotation | Passed, including ML-DSA-65 identity changes and classical-only handshake refusal |
| Harbor transfer | Eight local tenants passed |
| Encrypted archive creation and verification | Both profiles restored on the same host, six negative cases refused |

A management session admitted before client CA retirement could finish
one request. Harbor ingress required a restart to update worker trust.
A successful listener reload alone did not establish that clients could
verify the new chain. Check a fresh authenticated request after rotation.

## Reproduction

Use a clean disposable directory on Linux x86-64 with Docker and the
two pinned images already present. Build and Node download need network
access. Packaging, verification and all live checks run with external
networking disabled. From the repository root in Bash run

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-linux-sdk-tls"
work=$(mktemp -d /var/tmp/emda-tlsrc.XXXXXXXX)
read -r revision epoch < "$e/source"
test "$(git log -1 --format=%ct "$revision")" = "$epoch"
git archive "$revision" Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk deploy/harbor LICENSE NOTICE docs/LINUX_RELEASE.md CHANGELOG.md .github/workflows/release.yml | tar xf - -C "$work"
cp "$e"/{source,build.sh,node.sh,package.sh,run.sh} "$work/"
cd "$work"
sh build.sh >build.log 2>&1
sh node.sh >node.log 2>&1
sh package.sh >package.log 2>&1
sh run.sh >run.log 2>&1
```

Check return codes and compare the SDK and TLS test counts. The logs
include random test identifiers and timings. Rebuilding with another
toolchain can change the binary and package digests. To check the archived
evidence offline run `sha256sum -c SHA256SUMS` inside the result directory.

The Node archive checksum in node.sh came from the versioned
[Node distribution checksums](https://nodejs.org/dist/v24.19.0/SHASUMS256.txt).
The script extracts only the Node executable. The management gateway uses
a dedicated direct issuer for its client revocation test. The three-level
management rotation uses CA changes without client CRLs. This run does
not cover an external identity provider, active-volume encryption, remote
host fencing, operator PKI, signed artifacts or independent review.

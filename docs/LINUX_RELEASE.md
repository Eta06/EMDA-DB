# EMDA-DB for Linux x86_64

This document ships as `README.md` inside
`emda-db-<version>-x86_64-unknown-linux-gnu.tar.gz`. EMDA-DB is experimental
before 1.0; its Rust API and disk formats can change.

## Contents

| Path | Purpose |
| --- | --- |
| `bin/emda-server` | Network service and operator commands, built with the `server` and `packed-sql` features |
| `LICENSE`, `NOTICE` | EMDA-DB license and attribution |
| `THIRD_PARTY_LICENSES.txt` | License texts of the Rust crates in the dependency graph, including AWS-LC |
| `BUILD-INFO.json` | Version, source commit, target, features, binary SHA-256 and Cargo inventory |
| `SHA256SUMS` | Checksums of the files in this archive |

The binary also contains the Rust standard library (MIT or Apache-2.0).

Starting after 0.9.0, packaging follows normal and build dependencies in
the Linux Cargo metadata graph, excluding crates reachable only through
development dependencies. This includes build tools that may be absent
from the final executable. Before upload the workflow regenerates the
notice file from the same resolved graph and checks it byte for byte
with `package_linux_release.py verify --cargo-metadata`. Verification
without that argument checks archive integrity and reconstructs the
inventory from notice headers and the checked-out lock. Only the check
with Cargo metadata compares the full graph and license texts. Notice
headers retain crate-relative paths so nested components with the same
license filename remain distinguishable. The scan includes conventional
license, copyright and notice filenames and the manifest license file.
Source comments and other attribution requirements need separate review.

In packages built after 0.9.0, `BUILD-INFO.json` includes
`cargo_lock_sha256` for the complete source lock and a sorted `crates_io`
array for the Linux graph above. Each entry records the name, version,
declared license label and crates.io archive SHA-256 from Cargo.lock.
The license label can refer to the included license file. The checksum
covers the registry archive. It does not identify the compiled code or
separately inventory vendored C sources. License policy and security
review remain separate steps. Verify older releases with their tagged
packaging scripts.

## Requirements

The binary is built on Ubuntu 24.04 for x86_64 and links dynamically against
glibc. Older distributions, musl-based systems such as Alpine, and other
architectures are not supported by this archive. Build from source there.

## Verify and install

For 0.8.0 and earlier, follow the checksum instructions at the release
tag, for example [the 0.8.0 guide](https://github.com/Eta06/EMDA-DB/blob/v0.8.0/docs/LINUX_RELEASE.md#verify-and-install).
Those builds do not have signed provenance.

For releases starting with 0.9.0-alpha.1, download the archive and the release's
`SHA256SUMS` to an empty directory. Use an authenticated, current
[GitHub CLI](https://cli.github.com/manual/gh_attestation_verify) to verify
both files before extracting anything. Set `version` without the leading
`v` and set `commit` to the full commit ID from an independently trusted
checkout of that release tag. In that checkout, run
`git rev-parse "refs/tags/v$version^{commit}"` after setting `version`.
The suffix resolves annotated tags to the source commit. Copy the result
into the verification commands below. Stop if either verification fails.

```sh
set -eu
version=X.Y.Z
commit=REPLACE_WITH_TRUSTED_COMMIT_ID
repo=Eta06/EMDA-DB
package="emda-db-$version-x86_64-unknown-linux-gnu"
for asset in "$package.tar.gz" SHA256SUMS; do
  gh attestation verify "$asset" --repo "$repo" \
    --signer-workflow "$repo/.github/workflows/release.yml" \
    --source-ref "refs/tags/v$version" --source-digest "$commit" \
    --signer-digest "$commit" --deny-self-hosted-runners \
    --predicate-type https://slsa.dev/provenance/v1
done
sha256sum -c SHA256SUMS
tar -xzf "$package.tar.gz"
(cd "$package" && sha256sum -c SHA256SUMS)
"$package/bin/emda-server" --version
cat "$package/BUILD-INFO.json"
sudo install -m 0755 "$package/bin/emda-server" /usr/local/bin/emda-server
```

Checksums detect damaged or mismatched downloads. GitHub's signed build
provenance binds the file digests to the source commit and release workflow.
Earlier releases only provide checksums.

## Release identity rehearsal

From a trusted source checkout, set `assets` to the directory containing
both downloads and use the independently trusted version and commit above.
Run with Python 3.11+, authenticated gh and OpenSSL 3 or later. Set
`OPENSSL` to the executable path if the default is LibreSSL.

```sh
python3 scripts/release_signers.py "$assets" "$version" "$commit" \
  --check-identity > identity-controls.json
```

The tool fetches the trusted roots and verifies each asset online. It
replays each verified bundle locally against the same roots and bytes,
changing one requirement at a time. A different source ref, source commit,
signer commit and workflow must each fail. The original policy must pass
before and after the four checks. Keep the JSON only on exit zero.

The tool supports the public transparency log and certificate chain used
by [0.9.0](../benchmarks/results/2026-12-13-09-shipped/identity-controls.json).
It pins the gh 2.103.3 diagnostics. For the wrong workflow, gh gives a
generic issuer error. Only the paired control distinguishes the policy
change in that case. Review any change in chain layout, timestamp source
or CLI diagnostics before counting the exercise as passed.

## Run and operate

`emda-server <config.json>` starts the service and requires TLS. Operator work
uses subcommands of the same binary, for example:

```sh
emda-server keys ./server.json list example
emda-server encrypted-backup ./data ./data.emda-encrypted ./backup.key
emda-server encrypted-restore ./data.emda-encrypted ./restored-data ./backup.key
```

Configuration, credentials, systemd deployment and every operator command are
described in
[Self-hosted server](https://github.com/Eta06/EMDA-DB/blob/main/docs/SELF_HOSTED_SERVER.md).
Read the copy at the commit named in `BUILD-INFO.json` if `main` has moved on.
Systemd unit files are in the repository's `deploy/systemd` directory and are
not part of this archive.

## How the archive is produced

A release tag must point to a commit on main. Its main push must have
passed CI, macOS, desktop and web, disk exhaustion, filesystem I/O error
and compound range checks. Verify those runs before pushing the tag.

The release workflow's stable job runs the release checks, builds the server,
and calls `scripts/package_linux_release.py build`. Before upload, it unpacks
the server and runs the Node SDK suite against that exact executable.
Four simultaneous SQL readers check column order, row visibility and table
denial on both ordinary and economy projects over TLS. The release job
checks results without imposing a timing threshold on shared runners.
TLS checks also cover eight Harbor projects with
separate workers in a loopback-only container. In the same container,
the packaged binary must pass direct, Harbor and mutual TLS management
checks with both ECDSA P-256 and ML-DSA-65 test identities. The probe
requires rejection of classical-only key agreement and AES-128-only
peers on each path. It checks revocation with Python, Node and Rust
clients and rejects writes through ingress to a revoked worker. The
Rust client example is a test tool built separately from the archive.
The [packaged TLS gate](../scripts/check_packaged_tls.py) also runs the
revocation and rotation suites and a single-slot Harbor handoff check.
A read waiting for ownership confirmation must cause a concurrent batch
to receive `busy`. Both workers must retain the original data across
the round trip on ordinary and economy. Empty suites, skips and failures stop
publication. The listener preflight must reject an unused out-of-date
CA even if a different CA authenticates the listener.

The transfer drill injects lost claim
replies and worker process loss. A local provider substitutes for physical
volume fencing. The worker writes a fresh KV, document and SQL revision
after transfer and must recover it after SIGKILL. The unpacked server
must also recover its own acknowledged writes after SIGKILL and recover
both profiles after each earlier baseline server is killed with an unread
reply. The [successive crash drill](UPGRADE_DRILL.md#successive-writer-crashes)
also kills the candidate twice on the upgraded copy and checks SQL
atomicity and persistence after a separate session observes a write.
The [64-key and maximum-frame KV drill](../scripts/tests/test_wide_kv_recovery.py)
kills a fresh candidate on each profile with a truncated TLS application
frame, a fully sent request, an independently visible write with an unread
reply, and an acknowledged write. It checks point reads, grouped reads,
the complete key listing and a fresh post-recovery write. The single-key
case fills the entire 256 KiB JSON frame with a PUT including its envelope.
It checks an unchanged control key and exact old or new bytes at each cut.
Only the full-send cut without an observed result allows either state.
The SDK must retire the session on a simulated lost reply. This exercises
process loss with the operating system still running.
The workflow pins the 0.8.0 and 0.9.0 archives by SHA-256, uses only
baselines older than the candidate version core and rejects
skipped drills. Both profiles must pass a same-host encrypted backup and
restore using the packaged binary, including offline economy rebuild.
The candidate must also restore archives created by each baseline. The SDK
matrix exercises released and current Python and Node clients, direct
and proxied connections, an old reader on disposable upgraded and
reclaimed copies, and rollback to a preserved generation.

Before upload, the [Python SDK gate](../scripts/check_packaged_sdk.py)
runs every top-level `test_*.py` module in `sdk/python`. Live tests use
the extracted binary, including atomic writes across both profiles,
concurrent reads, refusal without partial writes, reclaim, restart and
shard loss. The gate rejects missing required modules, empty modules,
skips and incomplete execution. To replay from the checkout root, set
`EMDA_SERVER` to the absolute path of the unpacked executable and run
`python3.15 -B -m scripts.check_packaged_sdk`.

These checks do not establish hardware power-loss behaviour or cross-host
compatibility.

Once the build matrix and minimum Rust version checks pass, a separate
GitHub-hosted job downloads the tested artifact, checks its checksum file
and signs build provenance for the archive and external checksum file.
Only that job has permission to request an identity token and write
attestations. It has no repository checkout or release write access.

The publish job independently verifies the package against its checkout
without executing the downloaded binary. It checks the signed provenance
of both files against the repository, release workflow, tag and commit,
then confirms that the tag still resolves to that commit before publication.
Existing releases remain unchanged. Both new publications and reruns
must have the expected tag and prerelease status, be public, and return
an archive and checksum file identical to those verified in this run.
If this final check fails, inspect the remote assets before proceeding.
The workflow does not delete or replace a published asset.

Packaging is deterministic: the same binary, license files, commit and Python
version give the same archive bytes. This does not claim that compiling the
same commit twice gives an identical binary.

## Recover an interrupted draft upload

The publish job leaves existing drafts untouched and requires a public
release for success. If an upload stops partway through, pause publication
and identify the draft, tag, source commit and original release run.
Check that the tag still resolves to the reviewed commit and that the run
completed its signing job. Keep the tag immutable.

1. Download the original run's `linux-x86_64-release` artifact into a fresh
   directory. Verify both attestations using the commands above. Run
   `scripts/package_linux_release.py verify` with the original tag, commit,
   commit timestamp and artifact directory as in the publish job.
2. Compare any draft assets byte for byte with the verified files. Stop on
   unexpected assets, mismatches or missing provenance. For a confirmed
   partial upload, attach only missing files from the verified artifact.
3. Download both draft assets again and compare them to the originals.
   Check the release notes against `scripts/release_notes.py`, the tag and
   the prerelease flag. Publish only the verified draft. If the original
   artifact is unavailable, leave the draft unpublished and investigate.
4. Rerun the failed publish job with the same artifact and confirm the
   public download checks pass. Never replace public files or recreate a
   tag to bypass a failed check.

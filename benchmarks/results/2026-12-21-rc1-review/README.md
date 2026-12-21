# RC1 acceptance review · 2026-12-21

## Refreshed draft at 0d9ca459

All six push workflows and [recovery fuzzing](https://github.com/Eta06/EMDA-DB/actions/runs/50853750952)
passed. The [Linux workflow](https://github.com/Eta06/EMDA-DB/actions/runs/50856638719)
attested the x86-64 archive and SHA256SUMS against main. Publication was
skipped. The verified executable matched a63bc884 byte for byte. All 137
notice texts matched 67 crate sources. OSV reported no matches for 214
registry versions. The isolated Atlas install passed 73 Python SDK tests
and 20 Harbor and SQL checks. All [nine draft packages](downloads.sha256)
matched after download. The previous Linux package is superseded.
The signed Mac test below applies to the unchanged replacement ZIP.
The four open decisions in the release plan still block tagging.

## Earlier Linux evidence

Scope is the [a63bc884 Linux qualification build](https://github.com/Eta06/EMDA-DB/actions/runs/50703397539)
and the [separately built previews](../../../docs/PLATFORM_BUILDS.md).
[Earlier Linux and replacement Lens digests](previous-downloads.sha256) were checked after downloading the GitHub
draft. The Linux x86-64 executable is
`4a864e2fe1310866390d8e23d93d15020a162dbea5386ed2fa926f72b22aa364`.
The engine, SDKs, Cargo manifests, lock and tests are unchanged between
a63bc884 and b4ad354f. Packaging changed. Do not carry a decision over to
changed code or binaries without repeating affected checks. The six main
checks passed at a63bc884. Tag publication still requires six passing runs
on the exact tag commit and separate tag provenance.

## Contracts

Freeze the [supported surface](../../../docs/COMPATIBILITY.md) at RC1.
The stable 1.x guarantees start at 1.0.0. No intentional removal from the
0.9 public Rust surface was identified. Keep exhaustive matches and public
struct literals. New methods may affect method resolution. The optional
features retain the same rules when enabled. Internal layouts and hidden
helpers do not become public APIs.

[Rendered Rustdoc comparison](current-api.txt) on macOS against v0.9.0
covered ten feature sets. No declarations or implementation headers were
removed. Ten methods and 31 entries for KvPutEntry were added. The changes
match the Linux comparison at 090b6826, including trait implementations.
The only Rust source difference since that run is a test fixture revision.
To reproduce with Rust 1.100, export each source to v0.9.0 and HEAD, build
`cargo doc --locked --lib --no-deps` for each feature set listed in
[compare.py](compare.py), moving target/doc/database_engine to a fresh
directory named for the set within each export. Use no features for none.
Run `python3.15 compare.py` beside the two exports.

The macOS replay ran 74 tests with all features, including public consumers,
the service, remote session, RC crash tests and six old-file suites. Linux
V3 xattrs are covered by the separate Linux rehearsal. The 94 Linux tests
at 090b6826 used the same executable digest, mounted in place of the server
in integration tests. Python and Node API and wire contracts, packaging,
chain rotation and CRL tests passed 110 tests without skips using the
signed ARM Mac server where required. The test commands follow.

```sh
cargo test --offline --locked --all-features --test public_consumer --test archive_v09_fixture --test optional_v09_fixture --test mixed_v09_fixture --test economy_v08_fixture --test encrypted_v08_fixture --test rc_durability --test remote_session --test service --test mixed_v3_fixture
# Set EMDA_SERVER to the extracted native executable with Node on PATH.
python3.15 -B -m unittest scripts.tests.test_sdk_api_contract scripts.tests.test_sdk_wire_compat scripts.tests.test_sdk_frame_parity scripts.tests.test_node_consumer scripts.tests.test_tls_management_rotation scripts.tests.test_tls_chain_rotation scripts.tests.test_publish_crl scripts.tests.test_package_harbor_web scripts.tests.test_package_linux_release
```

## Upgrade

The previously released server archives for 0.8.0 and 0.9.0 target Linux
x86-64. The qualification run above used both pinned releases. Both passed
seed, upgrade, old-reader reopen, reclaim, old-reader reopen after reclaim,
preserved-generation rollback, SDK skew and encrypted recovery. A fresh
isolated Linux installation passed 73 installed Python client tests and 20
Harbor and SQL tests. Independent restore passed in both directions between
two Linux hosts on the same server bytes at 88db7d62, including six refused
archives per direction. A clock discrepancy initially prevented fresh TLS
connections in one direction. After clocks converged, both directions and
both profiles passed with fresh identities. Monitor for recurrence.

The downloaded Linux archive and SHA256SUMS matched the qualification
artifacts byte for byte. Both passed GitHub provenance verification against
main at a63bc884 with pinned signer, source and workflow. Prior identity
controls rejected four substitutions per asset. Follow the [upgrade procedure](../../../docs/UPGRADE_DRILL.md)
and [rollback exclusions](../../../docs/COMPATIBILITY.md). No prior Mac or
ARM server release exists for an in-place upgrade trial. New platform
downloads remain previews. This decision covers the rehearsed paths from
released artifacts. Repeat verification of any replacement archive before
publication. Main provenance cannot substitute for tag provenance.

## Durability

Replayed the [one-hour soak](soak.json) verifier on 77efcefe reports using
the matching executable digest. Both profiles verified 24,576 model entries
after restart. Ordinary had no busy replies and economy had two. The
[fuzz run](https://github.com/Eta06/EMDA-DB/actions/runs/50701820730) covered
[50 targets](fuzz.json) in 1,449,403 executions. Nine offline verifiers
reproduced 63 Linux fault summaries from [88db7d62](https://github.com/Eta06/EMDA-DB/actions/runs/50691716444).
These included 4,309 individual injections, 1,216 paired failures, 224 short
writes and 48 interrupted syncs. Of the latter 24 had uncertain outcomes.

The operator confirmed two physical Pi 5 cuts. Replaying
`scripts/power_cut_evidence.py` with `--require-atomic` and pinned preflight
and executable hashes reproduced the paired result. Ordinary recovered
consistently with 705 receipts including 235 batches. Economy matched 642
including 214 batches. Both final uncertain writes resolved to the earlier
state. The Debian 12 ARM64 executable digest was
`bfb30114f372836e8d58f03db7d5ad53cad2949e7874c380fe63a71d929d6715`.
Samsung MZVLQ1T0HBLB-00B, firmware FXM7AK1Q, write back, ext4 rw,noatime.
The system NVMe was shared with other services. This does not satisfy the
dedicated hardware condition. Raw private journals remain off-repository.

## Security and production

The packaged workflow exercised direct, Harbor ingress, worker and management
TLS, including downgrade refusal, root changes, expiry and revocation.
The ARM64 guest completed ordinary, native encrypted and economy LUKS2
restore drills. [TLS medians](summary.txt) were regenerated from 77efcefe
measurements on identical x86-64 bytes. Route columns give handshake,
wake read, total and warm read in microseconds, worker and ingress peak MiB,
then client and worker handshake bytes sent and received. Gateway rows give
handshake, request and total microseconds, bytes sent and received and peak
MiB. These are loopback trials with test issuers. RS256 federation and
release signing remain separate classical dependencies. Independent
cryptography review remains outstanding.

The OSV query on 2026-12-21 checked 214 registry versions with no matches.
This does not establish absence of vulnerabilities. All 137 notices were
checked against 67 crate archives. Thirty fleet, quorum, Ceph, Redfish and
term-provider tests passed. Four two-host handoffs denied stale writes and
reconnects with test callbacks. Neither host exposed a configured production
storage fencing provider during read-only inspection. No production failover
claim follows. A real deployment must prove old-writer exclusion and access
to the replacement endpoint. Do not automatically retry unknown outcomes.
An earlier incomplete macOS reply lacks a retained store for diagnosis.

## Signed Mac downloads

The [first clean-host check](https://github.com/Eta06/EMDA-DB/actions/runs/50848716382)
verified the download hashes before extracting the artifacts. The Apple
silicon runner accepted the DMG, verified its contents and ran the signed
server, Lens and relocated bridge tests. Both the Intel DMG and the
Universal app passed Developer ID and ticket checks on the Intel runner.
The runtime probe passed twice. The offscreen accessibility test then
aborted with a Metal assertion, `Target device architecture is nil`.

The [diagnostic repeat](https://github.com/Eta06/EMDA-DB/actions/runs/50849259300)
reported an Apple Paravirtual device on Intel. Exit 134 reproduced outside
the relocation sandbox, including with CA_DISABLE_GPU=1. Reproduce with
`Lens.app/Contents/MacOS/Lens --check-accessibility`. This failure affected the
superseded ZIP (SHA-256 `7924664044e19a55b224249389bb18bbd57f75c3e012e4d3a86d205a6c860d6b`).

The replacement built from fca53c0f uses shapes and keyed image swaps.
Apple accepted the Developer ID submission and the ticket was stapled.
The [signed download replay](https://github.com/Eta06/EMDA-DB/actions/runs/50853023492)
verified the new draft ZIP and both server DMGs on macOS 15. Both Intel
and Apple silicon reported an Apple Paravirtual device, passed the
accessibility check and completed the relocated application test.
[Source builds](https://github.com/Eta06/EMDA-DB/actions/runs/50852545127)
also passed on both architectures. The recorded Intel abort is resolved
on this configuration. Require a clean interactive launch, keyboard
and screen-reader checks on Lens and Harbor before distribution sign-off.

### Additional local checks against draft downloads

- [Encrypted-volume recovery and TLS](../../../docs/LUKS2_DRILL.md#linux-evidence) passed on Linux ARM64.
- [Harbor storage retirement](../../../docs/HARBOR_STORAGE_DRILL.md) passed on a local Linux NBD fixture. Production multi-host fencing remains open.
- [Firefox and Orca](../../../apps/harbor/ACCESSIBILITY.md) covered the offline importer with synthetic data.
- [Automated evidence review](../../../docs/RC1_SECURITY_EVIDENCE_REVIEW.md) identified gaps in the original private review packet. A separate local copy now includes the full workflow log, job metadata, archive, executable, package checksum list and notice verification log. The 25 file checks passed. Independent review remains open.

### Ceph RBD retirement on isolated Linux ARM64

The [three runs](ceph.jsonl) used fresh 64 MiB RBD images with exclusive
locking on a private Docker network in one disposable Ubuntu VM. Ceph
18.2.7 used one monitor and one BlueStore OSD backed by a 2 GiB file.
All eight placement groups were active and clean. This single-replica lab
does not provide redundancy. Two separate QEMU 10.0.13 gateway containers
used distinct pool-scoped CephX clients and private Unix sockets. The
controller used the guest's kernel NBD clients and the Harbor modules
from 0d9ca459. The test placement callback held state in memory.
The controller invoked Ceph commands inside the storage container.

1. Flush a unique 4 KiB block at 1 MiB through the first gateway. Verify
   the old key works from a separate client. Withhold retirement proof.
   Require rejection of the replacement claim, an unchanged watcher and
   a second acknowledged block immediately after the first.
2. Advance the term. Stop the first gateway by immutable container ID,
   verify it is stopped, revoke its CephX identity and let Harbor blocklist
   the recorded watcher. Discard the reply and repeat the epoch-2 claim at
   the next term. Exactly one gateway retirement ran in each case.
3. Require EIO on the **first** write through the retained old descriptor
   at 2 MiB. A later error cannot excuse an earlier acknowledgement.
   Reject a stale controller term. Connect the replacement, verify its
   distinct watcher and both old blocks, check the rejected block is
   zero, and flush a new block at 3 MiB. The original key failed a new
   RBD connection with exit 13. The replacement key succeeded.
4. Stop the replacement. A separate read-only librbd client compared
   SHA-256 values at all four offsets with the expected bytes. All matched.
   Both kernel devices returned to zero capacity. The private cluster,
   containers, credentials and network were removed.

The earlier raw NBD drill also reproduced its recorded result after
tightening the first-write assertion. The private experiment files are
identified below. The cluster bootstrap uses the Debian ARM64 absolute
RADOS class directory, since the default relative path failed to load
libcls_rbd on the first setup attempt.

```text
07db2b7cf5a542b84246141a9b61c4fc6ac8767c591f28d53dd447474a712afd  deploy/harbor/term_provider.py
19d739535175be72035e066819b2ce058086fb1c171af8457de1711a05cb1df0  deploy/harbor/ceph_nbd_fence.py
3f46835a24b16de5462c4abd60482228b2b40d68ac960fa7f5961dcff0141570  scripts/tests/harbor_storage_drill.py
e6d0921a319e5074240957258a018a939bf888d49d95124bfac93222270f84ae  bootstrap.sh
e3d97d247a67e6609778b5a3fb62ca2d010e31414d9b62cf6331bb8eff72dce9  run.py
```

This exercises real CephX revocation, session blocklisting and storage
I/O. The stop proof is for a container only. The test does not establish
independent host power fencing, network partition safety, multihost
quorum or end-to-end database recovery. Production approval remains open.

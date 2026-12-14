# Upgrade and restore from v0.5.0

The [upgrade drill](../scripts/upgrade_drill.py) builds the released server
and a candidate from resolved Git commits in a temporary directory. It uses
separate targets and throwaway stores. It never opens your running projects.
Use a clone with the v0.5.0 tag, Git, Cargo, Rust, OpenSSL and a Python 3.15
installation supporting X25519MLKEM768 and TLS_AES_256_GCM_SHA384.

```sh
python3.15 -m unittest scripts/tests/test_upgrade_drill.py
python3.15 scripts/upgrade_drill.py --base-ref v0.5.0 --candidate-ref HEAD \
  --json-out /tmp/emda-upgrade-result.json
```

Use a new private output path for the report. It includes local paths,
commands and temporary port numbers. The drill removes its scratch directory
on exit unless you use `--keep-temp`. A retained directory includes test
credentials, key files, plaintext stores and private keys. Use only on a
trusted host. The drill ignores uncommitted changes.

## Operator procedure

Stop writes and close the worker. Keep the previous binary, configuration,
credentials, keys, original data directory and verified backup until the
candidate has passed application checks. Never start both versions on the
same directory. To roll back before admitting new writes, restart the previous
binary on the untouched original. Once the new server acknowledges writes,
reverting to an old backup alone would lose those changes.

For an ordinary project with data and SQL, use the project archive commands
in the [server guide](SELF_HOSTED_SERVER.md). Restore into a new destination.
Enable the matching store key when restoring to encrypted stores. Before
cutover, check documents, KV entries, SQL and a restart on the copy.

For an economy project, back up the data store alone. There is no SQL log
for the two-store project archive command. Run these commands as the worker
account with the service stopped. Protect the archive key separately. Set
`MAX_LOG_BYTES` to a positive decimal byte limit covering the source log.

```sh
umask 077
emda-server encrypted-backup "$OLD_PROJECT/data" "$ARCHIVE" "$ARCHIVE_KEY"
emda-server encrypted-verify "$ARCHIVE" "$ARCHIVE_KEY" "$MAX_LOG_BYTES"
mkdir -m 700 "$NEW_PROJECT"
emda-server encrypted-restore "$ARCHIVE" "$NEW_PROJECT/data" "$ARCHIVE_KEY"
emda-server rebuild-economy-data "$NEW_PROJECT/data"
```

Restore directly at the final path. The selection references its checkpoint
by path. The restored store is plaintext. Set the correct owner, directory
permissions, economy quota and project configuration before serving it.
The rebuild requires room for the new index and temporary spill files.
It refuses an existing selection and an unwitnessed tail. If interrupted,
keep the archive and retry the restore in a fresh destination. See the
[Harbor guide](../deploy/harbor/README.md) for limits.

## Recorded run

On macOS arm64, the drill upgraded `ec51c284` (v0.5.0) to `a4bea8cb`
(v0.6.1) using Python 3.15.2, OpenSSL 4.1.0 and Rust 1.100.0.
Use `--candidate-ref v0.6.1` to reproduce the tagged run. Both builds used
Git archives, excluding local edits.
All 44 recorded commands met their expected outcomes, including
deliberate refusals. The temporary directory was removed.

- Ordinary projects retained short, inline and heap keys, binary values,
  overwrites, deletions, typed documents and parameterized SQL. The candidate
  wrote additional data, restarted and backed up the upgraded project.
- The candidate verified the old encrypted archives and restored both a
  native encrypted project and independent plaintext stores. Attempting to
  overwrite an existing project failed.
- Economy KV survived direct upgrade and reclaim. The plain restored log
  could not open as a managed store until the rebuild. The rebuild preserved
  the log hash, a second rebuild refused overwrite, and the managed project
  retained the restored keys and a new write across restart. SQL and document
  requests were rejected under the original KV-only configuration.
- SHA-256 manifests of all original file contents and archives matched after
  restore. This check does not compare file metadata or extended attributes.

This exercise covers a clean shutdown, local files and the server feature.
It does not test power loss, cross-host replication, Linux metadata witnesses,
packed SQL, Harbor ingress or a 64 MiB limit during rebuild. The v0.5.0
economy fixture has no documents.

## 0.6.1 to 0.7.0 candidate

The same 44-command drill passed on a clean macOS arm64 checkout using
the v0.6.1 tag (a4bea8cb) and aad4bbdd. Reproduce it with

```sh
python3.15 scripts/upgrade_drill.py --base-ref v0.6.1 --candidate-ref aad4bbdd
```

The environment used Rust 1.100.0, Python 3.15.2 and OpenSSL 4.1.0. The
four intended refusals covered project backup without a SQL store, restoring
over an existing destination, using a plain log as managed data, and
rebuilding over an existing selection. Original data and archive hashes
were preserved. The temporary directory was removed. The fixture uses
the original KV-only economy settings, even on the newer releases. It
does not cover an economy store with document or SQL rows.

## 0.7.0 to the 0.8 development tree

The 44-command drill passed on macOS arm64 with Rust 1.100.0 and Python
3.15.2 (OpenSSL 4.1.0). Both builds reported 0.7.0. The Git commits
identify the two builds. Local edits were excluded by `git archive`.

```sh
python3.15 scripts/upgrade_drill.py --base-ref v0.7.0 --candidate-ref da4e5539
```

For a KV-only economy project, restore the authenticated single-store
archive to a fresh private directory. **Run the offline rebuild before
starting the worker.** A bare restored log has no managed selection.
An economy project has no separate SQL store for the two-store backup
command. The drill confirmed both refusals, rebuilt the selection, and
verified the data on restart. It removed the scratch directory.

```sh
emda-server encrypted-restore "$archive" "$project/data" "$archive_key"
emda-server rebuild-economy-data "$project/data"
```

Follow the [operations guide](OPERATIONS.md) before changing a live route.
See the [separate mixed-data drill](../benchmarks/results/2026-12-12-cross-host-restore)
for Linux-to-macOS witness conversion and economy SQL and documents.

## Published Linux 0.7.0 package

On 2026-12-12 the [GitHub release](https://github.com/Eta06/EMDA-DB/releases/tag/v0.7.0)
archive was downloaded independently and checked with the package verifier
against tag commit `aad4bbdd`. Both the archive and unpacked checksums passed.

| Artifact | SHA-256 |
|---|---|
| Linux x86_64 archive | `e0273f551f80a5cdf8f640d70c266ee23dbb10c50468b39d8b0f27a34a153c4f` |
| Unpacked emda-server | `fd7eb4cb757646b4637cd22f89a8ce99293498fc62f9aeba5fdb67c2d08b8760` |

The unpacked executable passed the [cross-host verification](../scripts/cross_host_restore.py)
on Atlas Linux x86_64 in the Python 3.15 slim trixie container with two CPUs,
192 MiB and external networking disabled. The ordinary and economy archives
came from the [macOS fixture](../benchmarks/results/2026-12-12-cross-host-restore).
The four corrupt-archive and wrong-key checks were refused as expected.
KV, SQL and documents survived restore, subsequent writes, economy reclaim
and restart. This exercise used the default witness mode.

## SDK pairings

The matrix first checks a [damaged 0.9.0 log](../tests/fixtures/fold-damage-v09/).
The released engine folded over a deliberately changed byte in a superseded
record and still returned both current values. The candidate must reject the
copy with a record checksum error, leave it untouched and emit no success
report, even when the supplied SHA-256 matches the damaged bytes.

After every storage phase the candidate runs
[verify-plain-log](SELF_HOSTED_SERVER.md#offline-plain-log-verification)
on the stopped ordinary data and SQL logs and the shared economy log.
The driver checks lengths and digests against its own pre-scan manifest
and compares all files and V3 witnesses again after the scan. These
locally generated hashes detect changes during the drill. Historical
integrity still requires independent evidence.

[The upgrade matrix](../scripts/sdk_upgrade_matrix.py) takes a released
binary and a candidate binary on the local machine. It reads client
sources from commit `aad4bbdd` for 0.7.0 (default) or `09d5af8e` for
`--released-version 0.8.0`. Use `--released-version 0.9.0` for the SDKs at
the `v0.9.0` tag. The [alpha trials](../benchmarks/results/2026-12-12-09-alpha)
cover both baselines. Run from a full clone with Python 3.15, Node 24 and hybrid TLS.

```sh
python3.15 scripts/sdk_upgrade_matrix.py "$released_server" "$candidate_server"
cargo test --locked --features server,packed-sql --test service rust_client_
```

On macOS arm64, all eight combinations of two servers, two SDK revisions
and two profiles passed with Python 3.15.2 and Node 24.19.0. The candidate used
`6b0836b4`. Python wrote KV, SQL and documents. Node read all three, listed
keys and wrote back a value verified by Python. The new clients' conditional
replace and delete failed with `invalid_request` on v0.7.0 without changing
the value, and succeeded on the candidate. The separate Rust client tests
check conflicts, empty values, and local refusal of sharded conditional
requests. The matrix uses fresh data and does not downgrade existing stores.

### Persistent sessions and Harbor version skew

The matrix now runs the same checks directly and through both ingress
versions. For each worker, ingress path and profile, the script exercises
both SDK revisions. It uses a private Unix socket and the Harbor relay
to a fixed TLS worker. This isolates protocol compatibility from deployment
and wake policy. With either component at 0.7.0 a conditional operation
must return `invalid_request` and leave the bytes intact. Current SDKs
must refuse further sends locally on that session. A fresh connection
reads the original value. With both components upgraded, the session
remains usable after a successful conditional mutation.

### Batched KV and mixed versions

The [three-client checks](../benchmarks/results/2026-12-13-batch-upgrade/)
cover both storage profiles on each path above. Upgrade the worker and
Harbor ingress before enabling `kv_get_many` or `kv_put_many`. A 0.7.0, 0.8.0 or 0.9.0
worker or ingress rejects the new operation with `invalid_request`.
Clients retire the session and can read the original bytes on a new
connection. No automatic split into separate reads is allowed because
that would lose the single-state guarantee. A rejected batch write must
also leave both existing and missing keys unchanged. Never split the
write into individual requests. The [atomic write rehearsal](../benchmarks/results/2026-12-14-atomic-upgrade/)
checks both keys on fresh connections and opens upgraded stores with
the released reader before and after economy reclaim.

The [Linux package rehearsal](../benchmarks/results/2026-12-13-linux-package-rehearsal/) repeated the matrix on the unpacked
server at `009477df` against both published 0.8.0 and 0.9.0 binaries.

Build the probe with the candidate. The Linux packaging workflow supplies
`--rust-client` for both pinned upgrade baselines. Without it a manual
run covers Python and Node only.

```sh
cargo build --locked --features server,packed-sql --example kv_upgrade_client
python3.15 scripts/sdk_upgrade_matrix.py "$released_server" "$candidate_server" \
  --released-version 0.9.0 --rust-client target/debug/examples/kv_upgrade_client
```

### Preserved-generation rollback and reader compatibility

The script also creates a v0.7.0 ordinary project and an economy project with
documents and SQL enabled. Both have the same name in KV, documents and SQL.
It stops the old server, hashes the source tree, and upgrades a private copy.
After conditional KV replacement, document replacement and SQL update,
the old reader must see all three new values on a second stopped copy.
The drill repeats that read after grant-zero economy reclaim. Finally the
released server opens a copy of the preserved generation and must see only
the pre-upgrade values. Each stopped generation moves aside before the copy takes its original
absolute path, so a managed selection cannot read the preserved base
by accident. The script checks file contents and V3 metadata witness
digests on copies and preserved generations.

All 24 SDK combinations and all six storage phases passed locally on
macOS arm64 (Python 3.15.2, Node 24) using the following debug builds.

| Version | Server SHA-256 |
|---|---|
| v0.7.0 | `3c816587b2c93bff71f0201cf0e621a7f07dabd28bffdd9999c9d47750983e8b` |
| Candidate, server sources at eee0b4b9 | `2193026b5eb27828aaf843adbc11c2047ee5008220f714dd0d551d9651b3ce54` |

This fixture covers small default-format stores on one host. Only the V3 witness
is checked among extended attributes. No old binary touches the active copy.
A preserved generation lacks later writes, so follow the
[rollback procedure](OPERATIONS.md) before switching traffic.

The six storage phases also passed on Atlas Linux with the published
v0.7.0 server above and the [unpacked local candidate](../benchmarks/results/2026-12-12-harbor-transfer)
at 9f34c19c. The candidate binary SHA-256 was
`138a8b56c49b018ec8d2b2b9fd06b98d9c4bd055cf3a2993ac4d038b8c882ad8`.
The container had 192 MiB, no swap and no external networking. This subset
requires only Python with the SDK's TLS support. Use a trusted local
copy of the earlier SDK because the script imports it directly.

```sh
tmp=$(mktemp -d)
git show aad4bbdd:sdk/python/emda_db.py > "$tmp/released.py"
python3.15 scripts/sdk_upgrade_matrix.py "$released_server" "$candidate_server" \
  --storage-only "$tmp/released.py"
```

## Recheck from v0.7.0 to 742e2516

The [drill summary](../benchmarks/results/2026-12-12-upgrade-07/summary.json)
records the upgrade and recovery on macOS arm64. It omits local command
paths and the working-directory name. Historical JSON keys containing
`v050` label the source fixture regardless of the selected starting ref.
The recorded source here is the v0.7.0 commit `aad4bbdd`.

```sh
python3.15 scripts/upgrade_drill.py --base-ref v0.7.0 --candidate-ref 742e2516
```

Both projects survived upgrade, writes and restart. Restores included
an ordinary encrypted project, separate plaintext stores, and a data-only
economy restore followed by offline checkpoint rebuild. The archived
source copies were byte-identical after the exercise. An economy project
still has no separate SQL log for the ordinary two-store backup command.

The [SDK pairings above](#sdk-pairings) also passed with Python 3.15.2
and Node 24.19.0. The [matrix output](../benchmarks/results/2026-12-12-upgrade-07/matrix.txt)
covers both workers, direct access and both generations of ingress, both
profiles and both SDK revisions. Storage phases included previous readers
before and after reclaim and recovery from the preserved copy. Both binaries
for the SDK exercise were local debug builds with `server,packed-sql`.
This is source compatibility evidence. The release artifact drill is separate.

## Successive writer crashes

Use two trusted server binaries and a Python installation with the hybrid
TLS support described in the [SDK guide](../sdk/python/README.md). Point
TMPDIR at a private disk-backed directory on the filesystem under test.

```sh
python3.15 -B scripts/crash_upgrade_drill.py /path/to/released/emda-server /path/to/candidate/emda-server
```

The current drill kills the released writer after a KV send and preserves
its stopped storage. It opens a copy with the candidate, tests clean
restart and exercises economy reclaim. On the upgraded copy it kills
the candidate after fresh acknowledged KV, document and SQL edits and
an unanswered two-row SQL update. Both rows must recover together and
stay stable at restart. A third kill follows a separate session observing
a distinct update to both rows while its write reply remains unread.
The observed revision must survive. See the [two-platform results](../benchmarks/results/2026-12-13-successive-crashes).
Use only disposable storage. Process loss leaves the kernel running.

## Process loss during the 0.7.0 upgrade

The [Linux run](../benchmarks/results/2026-12-12-upgrade-07/crash-linux.json)
used the [published 0.7.0 archive](https://github.com/Eta06/EMDA-DB/releases/tag/v0.7.0)
(SHA-256 `e0273f551f80a5cdf8f640d70c266ee23dbb10c50468b39d8b0f27a34a153c4f`)
and a `742e2516` optimized candidate with server and packed SQL enabled.
Both reported 0.7.0 before the version bump. Binary digests identify the
two builds. Atlas ran the drill on ext4 with Python 3.15.3 and OpenSSL
3.5.10 in one network-isolated container with 256 MiB and two CPUs.

Each original process acknowledged KV, document and SQL edits. The driver
sent a final 64 KiB value over an existing TLS session and killed that
process without reading a reply. It preserved the stopped directory and
copied it back to the original absolute path before opening it with the
candidate. Content hashes and Linux extended attributes matched, including
two metadata witnesses for ordinary and one for economy. Both profiles
retained all acknowledged state. The final key retained its previous
value through restart and, in economy, through reclaim and another restart.
The driver also accepts the complete new value if it remains stable.
It cannot establish that the worker reached an append or demonstrate
power-loss durability. Use disposable data only.

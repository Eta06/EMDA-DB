# Foundation failure and recovery coverage

This inventory maps the current contract to concrete local evidence. It is not
a statement of production readiness or proof of hardware behavior. The
[storage and transaction contract](STORAGE_TRANSACTION_CONTRACT.md) defines the
actual guarantees and assumptions; the [foundation follow-up](FOUNDATION_FOLLOW_UP.md)
tracks work that remains open. "Process kill" means termination while the OS
continues running and does not model loss of kernel or device caches.

| Area | Current evidence | Important remaining limits |
| --- | --- | --- |
| Store initialization and identity | [Ten selected creation boundaries](INITIALIZATION_AND_STAGING_BOUNDARIES_2026_11_06.md) are interrupted with returned errors and process kills. V2/V3 truncated headers and damaged V3 identity anchors fail closed and preserve evidence. | Tests do not inject every kernel failure within every write or directory operation, nor establish persistence across real power loss. |
| Atomic commits | [Synthetic persistence-state matrix](../tests/commit_crash_matrix.rs) covers log prefixes crossed with torn V2/V3 witnesses on both writable recovery paths. [Actual atomic commits](../src/store/commit_process_tests.rs) are killed at selected append, synchronization and witness boundaries for both writers. Successful recovery keeps the earlier acknowledged values and exposes the whole batch or the prior state; partial records fail closed. | The synthetic model covers specified prefixes, not every storage reorder or checksum collision. Process termination is not power failure, and a failed request can have an unknown outcome. |
| Authority-backed document commits | [Process kills on macOS and Linux](../benchmarks/results/2026-11-19-retained-document-commit-kills/README.md) interrupt commits at authority intent, append, log and witness synchronization, and final authority installation. The tests verify document, index and raw receipt atomicity, fail-closed recovery of a simulated torn tail, and a subsequent acknowledged write surviving reopen. | The file authority lives in a separate local directory for this test. The simulated tear is one final-byte truncation. The test covers neither physical persistence ordering nor failure of an independent authority host. |
| Independent group commits | [Actual grouped-write kills](../src/store/group_commit_process_tests.rs) cover selected append, sync and witness boundaries, with a prior acknowledged write, three queued writers and both recovery paths. A [concurrent-writer kill race](../tests/concurrent_kill_history.rs) checks acknowledged unique writes from four workers on both writer and recovery paths. A further [update/delete kill campaign](CONCURRENT_UPDATE_KILL_2026_11_06.md) checks each writer's latest acknowledged or in-flight state. Other fault tests cover every byte of a partial vectored append and group synchronization errors. A [kernel file-size-limit test](../tests/kernel_file_limit.rs) exercises both SIGXFSZ termination and returned EFBIG after zero or partial single-record appends on both writer and recovery paths; it preserves earlier bytes and witnesses. | Independent writes are not one atomic batch. A partial tail can make the store unavailable until investigated; file-size limits are not a physical ENOSPC or power-loss simulation, and the tests do not exhaust concurrent schedules or storage failures. |
| Backup, restore and upgrade | [Interruption tests](INITIALIZATION_AND_STAGING_BOUNDARIES_2026_11_06.md) cover staged writes, witness installation, publication and retry for V2/V3. Backup tests also exercise truncation, corruption, existing destinations and injected ancestor-sync failures. A [concurrent backup model](../tests/backup_concurrent_model.rs) checks acknowledged bounds and atomic pairs from four independent writers on both writable paths. Kernel [file-size-limit](../tests/kernel_file_limit_copy.rs) and [disposable tmpfs ENOSPC](../tests/enospc_tmpfs.rs) checks test failed backup, restore and upgrade copies under byte and inode exhaustion with unchanged source and backup, no partial publication and successful retry. | Concurrent schedules are sampled, not exhaustive. The ENOSPC check uses tmpfs, not a physical disk. An independent off-host restore and physical power-loss drill remain deferred; checksums are not authentication or a substitute for independent backups. |
| Directory creation and publication | [Directory tests](../src/directory.rs) inject errors at each resolved ancestor; backup/restore/upgrade and checkpoint tests check failures after publication. The caller receives an uncertain result when publication may have happened. | Symlink alias directories are caller-owned. Not every possible filesystem error, partial directory update or noncooperating process is simulated. |
| Staging and cleanup | [Cleanup ordering tests](../src/staging/ordering_tests.rs) check parent synchronization, marker retention on injected failure, live-lock exclusion, hard-link fallback and process kills. The staging cleanup fuzzer exercises recognized and malformed entries, symlinks and retry. | Cleanup assumes trusted, cooperating directories and is not secure erasure. OS-level tests cannot prove physical persistence ordering. |
| Checkpoints and compaction | The [foundation follow-up](FOUNDATION_FOLLOW_UP.md) links targeted fault, interruption and reference-model tests for checkpoint selection, rollover and compaction. Verified copies are checked before publication, with uncertain outcomes after some sync failures. | Coverage is selected rather than exhaustive; online reclamation, bounded memory and bounded recovery remain incomplete. |
| Disk budget records | Installs, limit changes, removals and reconciliations are [classified](../src/checkpoint_store/online/tests/budget_outcomes.rs) with an injected directory sync failure after each publication, and a reopen loads the visible record. Budgeted opens remove abandoned stages before measuring. Kills of a budgeted automatic rollover at its four publication boundaries [reopen with every file charged](../src/checkpoint_store/tests/automatic/crash.rs). The hosted Linux syscall campaign injects `EIO`, `EAGAIN` and `ENOSPC` into a budgeted first automatic enable on V2 and V3. | Logical file lengths, not block allocation. The record format is unchanged, so an in-memory automatic reservation relies on the open's stage cleanup after a crash. One budget per managed store, not a project quota. |
| Automatic checkpoint configuration and rollover | Configuration enables and disables are covered by syscall campaigns and process kills. Rollovers are killed at slot staging and publication and at selection staging and publication, with and without a disk budget. Pinned slots under a budget are never reused. | Selected boundaries on a running OS. Concurrent maintenance outside the writer gate is checked through the shared budget, not a model of every interleaving. |
| Online checkpoint handoff and reclamation | Process kills and injected errors at initial copy, before and after the exchange, and at retirement are covered. Bounded reopen after each is exercised, and the namespace syscall campaign is run. The retired-history limit is refused before any work, or under the final barrier with the candidate left for cleanup and a reopen. Concurrent readers and writers run during a pinned handoff. | The final pause grows with the store. Retired generations pinned by snapshots keep disk space until released. |
| Deferred covered-prefix verification | A deferred open is admitted at exactly the checkpoint plus suffix bytes. Damage to an obsolete covered record is found only by `verify_covered_prefix`, which fails the store closed. A damaged live value fails its read. A pending tail is adopted with the full hash. | The opt-in mode does not detect damage that no read touches until verification runs, and CRC-32 does not resist deliberate substitution. |
| Checkpoint block cache | Cached verified blocks stay correct after on-disk damage, while uncached reads still fail verification. Eviction, rollover and snapshot sharing are tested. | Logical bytes only. Allocator and map overhead, and total process memory, are outside the limit. |
| Transactions and concurrency | Serial-history models, including [deletion, reinsertion and conditional operations](../benchmarks/results/2026-11-06-delete-reinsert-model.json), deadline/cancellation races and document/index recovery checks are linked from the [foundation follow-up](FOUNDATION_FOLLOW_UP.md). | The models are finite and do not cover every interleaving, multi-process writer configuration or deployment workload. |

Completed checks establish behavior only under their named models and the
contract's filesystem, synchronization and cooperative-lock assumptions. The
prioritized local work remains broader fault and concurrent-history coverage,
representative memory/I/O and repeated-restart measurements, and a later
comparable cross-engine rerun. A [single physical cut](../benchmarks/results/2026-11-26-physical-power-cut)
on a Pi 5 with ext4 recovered 497 acknowledged batches at `45e457c6`.
It covered the ordinary store only. The current [hardware qualification
gate](RELEASE_RISKS.md) remains open. Off-host exercises cover an
[ordinary Store backup](../benchmarks/results/2026-11-26-offhost-store-backup-restore/)
and [encrypted archives for both profiles](../benchmarks/results/2026-12-12-08-shipped/).

## Running filesystem EIO injection

On Linux with `strace`, [`sync_eio_campaign.py`](../scripts/sync_eio_campaign.py)
first traces successful initialization and V2/V3 ordinary and checkpoint-backed
writes and atomic batches, backups, restores, upgrades, checkpoint creation, rollover and
separate-copy compaction. It then uses a fresh
disposable fixture to inject `EIO` at each observed `fsync`
and `fdatasync` ordinal, checking previously acknowledged values after reopen,
the source, reference backup and trusted checkpoint, and every copy visible after an error. Each
injection is repeated with each writable recovery path reopening first. A
successful action must be visible; a failed write may have an unknown outcome.
For initialization, the new store uses the filesystem's default supported
format; existing partial target files and metadata must not be rewritten by a
failed reopen. A compacted checkpoint's digest is recomputed from that same
output for corruption checking, so it is not independently authenticated.
The driver retains a partial report and active-case metadata if it fails;
its temporary fixture is removed on exit.

```sh
cargo build --release --locked --example sync_failure_probe
python3 scripts/sync_eio_campaign.py --directory /path/to/disposable-fixtures \
  --output /path/to/new-sync-eio-result.json
```

The directory must already exist. The [GitHub workflow](../.github/workflows/sync-eio.yml)
runs the sync campaign on relevant changes, both with a single injected error and
with `--persistent-errors`, which also fails later calls of the selected
syscall. Batch cases check that two inserted values and a deletion appear
together or not at all. The latter mode checks visible staging ownership and cleanup after errors
stop. The same driver accepts `--syscall-set data`, `read`, `open`, or
`namespace` for one-shot EIO at successful-path calls that target the disposable
fixture. It indexes all calls, selects only fixture path/descriptor arguments,
and rejects multi-process traces because injection counters are per process.
Some cleanup unlink errors may be reported after an operation has succeeded;
the verifier checks the published copy and subsequent cleanup in those cases.
The [460-case local run](SYNC_EIO_CAMPAIGN_2026_11_06.md) records an earlier
sync fixture, checks and limitations. These inject returned errors on a running
OS; they do not exhaust calls reached only on failure paths, inject every
syscall or combination of errors, model storage reordering or establish physical
power-loss or off-host restore behavior.

The same driver also accepts `--error EINTR`, `EAGAIN`, `ENOSPC` or `EDQUOT` for
one-shot returned-error injection. An interrupted call may be retried and the
operation may still succeed; successful outcomes must be visible on recovery.
These synthetic return values do not deliver a real signal or create actual
disk/quota exhaustion. The separate isolated tmpfs check exercises real
kernel `ENOSPC`.
The [EAGAIN campaign](WOULD_BLOCK_FILESYSTEM_FAILURES_2026_11_14.md) records
selected filesystem and lock paths separately from transaction conflict
classification.
The filesystem workflow's manual `full_eintr` option runs the broader
interrupted-call matrix on GitHub and preserves each syscall group's report.
The [November 24 Linux campaign](../benchmarks/results/2026-11-24-full-linux-eintr/README.md)
verified 4,906 injections and retained all nine reports.
[`verify_one_shot_fs_results.py`](../scripts/verify_one_shot_fs_results.py)
checks a completed one-shot report for every selected ordinal, both recovery
orders and the requested returned errno. It checks retained summaries, not
unobserved calls or authenticity of the report.

[`double_eio_campaign.py`](../scripts/double_eio_campaign.py) adds a separate
two-error model. For each selected data, namespace or synchronization error on a successful path,
it discovers synchronization and fixture-removal calls subsequently reached
on that error path; each selected later syscall is then failed in turn,
with both recovery orders. A malformed marker left without a payload must be
reported as skipped and remain unchanged; recognized payloads must be cleaned
when errors stop. It can select two failures of the same synchronization or
removal syscall. This covers selected two-error combinations, not arbitrary
multiple failures or all failure-only paths.

With `--primary-mode sync --all-sync-paths`, the first injected error may hit
any synchronization observed on the successful path, including resolved
publication ancestors. The driver verifies the traced descriptor belongs to
the fixture or one of its ancestors; the second error is chosen from later
sync and fixture-removal calls on that error path.

The paired-error driver writes a small `<output>.progress.json` sidecar for
the current or most recent case and periodically snapshots its full results.
It forces a complete snapshot on normal completion or a caught failure. After
an abrupt driver termination, the main partial report can lag behind the
sidecar; preserve both files. `--snapshot-interval 0` requests a full snapshot
after every driver update.

[`verify_double_eio_results.py`](../scripts/verify_double_eio_results.py)
independently checks a completed report for every selected primary ordinal,
every recorded later failure and both recovery orders. The hosted workflow
runs it on each paired-error report. It verifies the retained trace summary and
probe results; it does not authenticate those records or prove unobserved
syscalls and physical failures were covered.

[`concurrent_eio_campaign.py`](../scripts/concurrent_eio_campaign.py) injects
witness-write or log-sync EIO while four independent writers run. It checks every observed
acknowledgement and each failed request through both recovery paths. `strace`
counts the selected injection ordinal per traced thread. A failed request can
recover in full, and its outcome remains unknown. This does not model partial
syscall success or physical power loss.

## Running the isolated ENOSPC check

The ignored Linux test fills its filesystem to provoke a real kernel `ENOSPC`.
It checks a caller confirmation, requires an empty tmpfs of 2–16 MiB with
16–256 inodes, and creates only disposable test fixtures. Do not point it at a shared filesystem. The
runner creates a container with a dedicated 8 MiB, 64-inode tmpfs, a read-only
root, no network or capabilities, and mounts only the built test executable read-only.
It removes its own container and records the result. The pinned image must be
available locally first:

```sh
docker pull debian@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2
cargo test --release --locked --no-run --test enospc_tmpfs --message-format=json > /path/to/enospc-build.jsonl
python3 scripts/run_enospc_container.py --cargo-json /path/to/enospc-build.jsonl --output /path/to/new-enospc-result.json
```

A [five-run local campaign](../benchmarks/results/2026-11-06-tmpfs-enospc.json)
completed 50 scenarios on `ae7ff03`; a [later campaign](../benchmarks/results/2026-11-06-tmpfs-inodes-enospc.json)
completed 85 byte- and inode-exhaustion scenarios on `5162c77`. The [dedicated
GitHub workflow](../.github/workflows/enospc.yml) runs this check on relevant changes. The normal Rust suite leaves it ignored because it
requires the isolated filesystem. The test does not establish actual disk
exhaustion behavior on all filesystems, physical power-loss durability or an
off-host restore.

The bounded rebuild matrix adds eight cases spanning full-log and trusted-base
suffix rebuild, V2 and V3 witnesses, and byte and inode exhaustion. Each case
rolls back the witness for a complete 256-put batch, then leaves enough space
for the spill stage to start. A Linux ARM64 trace with Rust 1.85.0 confirmed
four kernel `ENOSPC` errors writing the first spill run and four creating its
offset sidecar. The rebuild returns `NotPublished`, preserves the old witness
and selection, and leaves no new source entries. After the filler is removed,
the retry advances the witness, matches the full-replay checkpoint byte for
byte, and reads every value after managed reopen.

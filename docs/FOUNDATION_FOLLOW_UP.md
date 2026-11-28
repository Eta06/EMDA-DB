# Foundation and storage follow-up

This is the handoff for work remaining from roadmap priorities 0 and 1. It is a checklist, not a statement that the prototype is production-ready. Update it when work is completed, and link the relevant implementation and evidence.
The [failure and recovery matrix](FOUNDATION_FAILURE_MATRIX.md) maps current evidence and its limits to the storage contract.

## Verified local release evidence

- **Step 1.** The published [macOS and Linux checks](../benchmarks/results/2026-11-24-source-reservation-hosted-smoke/README.md)
  and [filesystem fault runs](../benchmarks/results/2026-11-24-source-log-read-reservation/README.md)
  cover the current storage baseline. The [cross-volume drill](../benchmarks/results/2026-11-24-macos-cross-volume-restore/README.md)
  restored and verified the snapshot with the original store moved aside.
  The failure matrix names the exercised fault model. Broader fault coverage
  and representative workload measurement remain open below.
- **Step 2.** The [million-key recovery gate](../benchmarks/results/2026-11-24-million-key-four-writers/README.md)
  passed on macOS and Linux with four writers and complete ordered
  verification after each epoch. Linux checkpoint and retained workers
  completed 24 mutation, reopen and verification phases under a 48 MiB
  process address-space ceiling, including checkpoint rollovers and a
  retained rotation. Setup and control workers ran uncapped. Project-wide
  quotas, broader reclamation and recovery work remain open.

## Deferred to later Codex sessions

- [x] Physical power-loss validation on explicitly identified disposable hardware. Define the filesystem, storage device and failure procedure; check acknowledged writes, metadata witness behavior, recovery and preserved evidence. A process kill is not a physical power failure. Do not perform destructive testing on a production server. On `45e457c6`, the owner [cut power](../benchmarks/results/2026-11-26-physical-power-cut/README.md) to a Raspberry Pi 5 (8 GB, aarch64 Linux) with a Samsung MZVLQ1T0HBLB-00B NVMe on ext4 (`rw,noatime`) while it acknowledged atomic `Store::write_batch` pairs of 4 KiB values. The Mac fsynced each receipt. The boot ID changed, and an ordinary open recovered all 497 acknowledged batches, 994 values, byte for byte. This is one cut, one workload and one configuration. Other hardware, maintenance boundaries and unacknowledged writes are not covered.
- [x] Off-host backup and restore drill on an independently identified target. Verify restored content and report transfer, filesystem, failure and isolation assumptions. A separate directory or filesystem on the same VM is not an off-host drill. On `34b2bca8`, an [ordinary `Store` backup made on macOS APFS](../benchmarks/results/2026-11-26-offhost-store-backup-restore/README.md) went over SSH, alone and with matching SHA-256, to an independent x86_64 Linux KVM guest on ext4. A network-less container with the backup mounted read-only restored exactly 99 records and checked every value. A deleted key and a write acknowledged after the backup were absent. This covers one synthetic ordinary-store backup with a clean restore; checkpoint, managed, retained and online stores, document archives, other backup modes and restore after a host failure are not covered.

## Priority 0: remaining local foundation work

- [x] Run native stable-Rust correctness checks on an Apple-silicon macOS 15.8.2 runner: [720 tests across 87 binaries passed](https://github.com/Eta06/EMDA-DB/actions/runs/42157601106), including V2 writes, transactions, backup/restore, process termination and recovery. The [first run](https://github.com/Eta06/EMDA-DB/actions/runs/42157059043) failed two document tests that assumed Linux-only atomic directory exchange; those cases are now Linux-gated, and the passing native run checks that unsupported handoffs return `Unsupported` without changing the source. This is not a physical power-loss test; V3 metadata witnesses and atomic compaction handoffs remain Linux-only.
- [x] Run the complete native macOS suite with both stable and the minimum supported Rust 1.85.0. The [Apple-silicon matrix](https://github.com/Eta06/EMDA-DB/actions/runs/42158413310) passed 720 tests across 87 binaries on each toolchain. This is a hosted-runner result, not physical power-loss validation.
- [x] Expand interruption and failure injection across initialization, commit, backup, restore, upgrade and every directory-sync boundary. Record which persistence states the model covers and does not cover. The [failure matrix](FOUNDATION_FAILURE_MATRIX.md) now records evidence and remaining limits for each persistence area, including disk-budget records, budgeted automatic checkpoints, online handoff, deferred prefix verification and the block cache.
  A disk-budgeted automatic rollover is killed at its slot staging and
  publication and its selection staging and publication. A reopen without
  manual cleanup leaves no stage, nothing pending or reserved, and a charge
  equal to the files measured on disk. The acknowledged value survives and
  later rollovers stay within the charge
  ([test](../src/checkpoint_store/tests/automatic/crash.rs)). These are
  process kills on a running OS, not power loss.
  The hosted Linux syscall campaign now also injects `EIO`, `EAGAIN` and
  `ENOSPC` at each observed sync and namespace call of a first automatic
  checkpoint enable under a disk budget, on V2 and V3. After each case it
  checks the classified outcome against the configuration published. It
  also checks that an ordinary open refuses the budgeted directory, and
  that a managed reopen has every acknowledged value, nothing pending or
  reserved, and a charge equal to the files on disk. Its first hosted run
  verified 140 injected failures across V2 and V3.
- [x] Exercise [4,712 selected `EAGAIN` syscall injections](WOULD_BLOCK_FILESYSTEM_FAILURES_2026_11_14.md) across both formats and recovery orders, including synchronization, locks, data and metadata reads/writes, opens, path reads and namespace operations. All retained coverage reports passed independent verification. These are synthetic returned errors, not partial syscalls or a complete persistence model; broader fault coverage remains open above.
- [x] Inject `EAGAIN` into [320 concurrent transaction cases](WOULD_BLOCK_FILESYSTEM_FAILURES_2026_11_14.md#concurrent-transaction-failures), verify observed acknowledgements and atomic failed-request outcomes through both recovery paths, and require a reported `WouldBlock` failure in each case. A failed transaction recovered in every case; the reported kind alone is not a conflict marker. Physical power-loss behavior and exhaustive schedules remain untested.
- [x] Repeat the [320 concurrent-failure cases for independent writes](WOULD_BLOCK_FILESYSTEM_FAILURES_2026_11_14.md#concurrent-independent-writes), including observed grouped appends. Both recovery paths checked 381 observed acknowledgements and 1,280 failed requests, of which 530 were present after reopening. These are sampled returned errors, not physical power-loss tests.
- [x] Exercise additional [initialization, backup, restore, upgrade and staging boundaries](INITIALIZATION_AND_STAGING_BOUNDARIES_2026_11_06.md), including process termination, returned errors, damaged V3 identity anchors and cleanup synchronization failures. Preserve ownership markers until payload removal or publication is synchronized. The new checks do not establish physical power-loss behavior or complete the broader fault matrix.
- [x] Check 26,640 synthetic atomic-batch and independent-record recovery states across V2/V3 witness tears, log prefixes and both writable recovery paths. Atomic batches remain all-or-nothing; independent record prefixes can be adopted individually. This finite persistence-state model does not establish physical power-loss behavior or exercise a live group-commit schedule.
- [x] Kill 32 actual atomic-batch commits at selected log and witness I/O boundaries across V2/V3 and both writable backends. Verify store-lock exclusion, all-or-nothing recovered batches and fail-closed handling without rewriting partial records. This uses the running OS and does not cover every possible commit schedule or physical power loss. A [paired local restore comparison](STAGING_RESTORE_COMPARISON_2026_11_06.md) records the successful staging path before and after the cleanup fix.
- [x] Kill 16 actual groups of independently queued ordinary-store writes at selected append, log-sync and witness boundaries on V2/V3. Verify an earlier acknowledged write, recovery on both writable paths and evidence preservation for a partial grouped record. These selected process-level schedules do not prove power-loss safety or transaction semantics across independent writes.
- [x] Race four independent writers against 16 process kills across V2/V3 and both writable backends. Each case tracks 1, 8, 32 or 128 acknowledgements and checks them after both recovery paths, or checks that a rejected log and witness are unchanged. Stable, Rust 1.85 and release runs each recovered all 16 local cases. Twenty further release repetitions recovered all [320 cases and 13,520 observed acknowledgements](../benchmarks/results/2026-11-06-concurrent-kill-stress.json). Acknowledgements received after the parent stops reading are outside the observed set; the test does not establish power-loss behavior or guarantee that a write was in flight at every kill.
- [x] Extend process-kill testing to four writers repeatedly updating and deleting their own keys. A clean [800-case campaign](CONCURRENT_UPDATE_KILL_2026_11_06.md) observed 36,397 acknowledgements including 11,070 deletes and checked each writer's latest acknowledged or in-flight state after both recovery paths. The test drains complete events after termination, but samples schedules and does not establish physical power-loss behavior.
- [x] Check [concurrent transactions under process kills](CONCURRENT_TRANSACTION_KILL_2026_11_06.md), including a deliberately staged but unsubmitted transaction. A 1,600-case run recovered all 70,003 observed acknowledgements on both writable paths and excluded the held marker. This samples schedules with the OS still running and does not establish physical power-loss behavior.
- [x] Exercise 40 actual Linux file-size-limit failures on V2/V3 and both writable paths, with zero or partial append at five offsets and both SIGXFSZ and returned-EFBIG behavior. Both recovery paths preserve the log, witness and prior bytes; zero-byte failures recover the acknowledged key and partial records fail closed. These are process-local limits, not physical ENOSPC or power loss. See the [failure matrix](FOUNDATION_FAILURE_MATRIX.md).
- [x] Exercise [real short file writes followed by retry or synthetic EIO](SHORT_WRITE_FAILURES_2026_11_14.md) on ordinary and checkpoint-backed operations, atomic batches, V2 witnesses and concurrent grouped writes. All 224 cases passed; failures preserve torn evidence and may require investigation or restore. These selected userspace faults do not establish physical power-loss behavior.
- [x] Exercise 36 kernel file-size-limit failures across V2/V3 backup, restore and format upgrade, at three limits and with both SIGXFSZ termination and returned EFBIG. No failed copy is published; source data, witness and backup stay unchanged; cleanup and a complete retry succeed. These disposable-process checks do not simulate physical ENOSPC, off-host recovery or power loss.
- [x] Exercise real kernel `ENOSPC` in a guarded, disposable 8 MiB tmpfs for V2/V3 single writes on both writable paths and for backup, restore and upgrade. Check preserved evidence, fail-closed partial records, no partial-copy publication and successful copy retries. A [five-run campaign](../benchmarks/results/2026-11-06-tmpfs-enospc.json) passed all 50 scenarios on `ae7ff03`. The [dedicated hosted workflow](https://github.com/Eta06/EMDA-DB/actions/runs/42145707956) passed the isolated test; tmpfs does not establish physical disk or power-loss behavior.
- [x] Extend the guarded tmpfs check to exhaust its limited inodes, then verify failed initialization and V2/V3 backup, restore and upgrade can be retried without losing or publishing partial data. A [five-run campaign](../benchmarks/results/2026-11-06-tmpfs-inodes-enospc.json) on `5162c77` passed 85 byte- and inode-exhaustion scenarios. This exercises a distinct kernel `ENOSPC` cause on tmpfs, not physical disk or power loss.
- [x] Repeat the [real tmpfs byte and inode exhaustion test](../benchmarks/results/2026-11-14-shared-checkpoint-view-enospc.json) in a disposable isolated container on `89319db` after sharing the V3 checkpoint view handle. Both writable paths and the documented copy/retry cases passed; physical disk and power-loss behavior remain outside this check.
- [x] Add a Linux `strace` campaign that injects `EIO` at each `fsync` and `fdatasync` ordinal observed on successful initialization, V2/V3 ordinary and checkpoint-backed writes, backup, restore, upgrade, checkpoint, rollover and separate-copy compaction paths. It gives both writable recovery paths a turn reopening first, verifies acknowledged values, preserves the source, reference backup and trusted checkpoint, checks published copies and partial initialization evidence, and retains the active case on failure. An earlier [460-case local run](SYNC_EIO_CAMPAIGN_2026_11_06.md) passed on `ede2aa5`; failure-only extra calls and physical persistence ordering remain outside its scope.
- [x] Extend the syscall campaign with a persistent-error mode: after each selected ordinal, later calls of that syscall also return `EIO`. Check that visible staging payloads retain valid owner markers and that the fixture's top-level staging names are cleaned when errors stop. This exercises some error-path synchronization calls, not all possible multi-syscall failures or power-loss reorderings.
- [x] Run the expanded [one-shot and persistent-error campaigns](SYNC_EIO_EXTENDED_2026_11_06.md) on `bcddef4`: 1,396 checked cases across both recovery orders. New-store initialization used the filesystem's default V3 format; a compacted checkpoint's digest was recomputed from that output and is not independent authentication.
- [x] Extend syscall EIO injection to fixture data, metadata, reads, opens and namespace operations. A clean [1,772-case campaign](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md) on `373b00a` checked both recovery orders and subsequent cleanup; these are returned errors, not physical power-loss tests.
- [x] Inject a second sync failure after selected data or namespace errors. A clean [258-case double-error campaign](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md#a-second-failure-during-cleanup) on `b067750` checked both recovery orders, published copies and later staging cleanup. This does not cover all multiple-fault combinations or physical power loss.
- [x] Extend paired failures to removal calls after the first error. A clean [982-case campaign](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md#a-second-failure-during-cleanup) on `415273c` checked later cleanup and preserved 32 malformed marker-only remnants without unmarked top-level payloads. Same-syscall pairs, arbitrary nested entries and physical power loss remain outside the model.
- [x] Extend paired failures to [the same synchronization or removal syscall](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md#repeated-failures-of-the-same-syscall). A clean 1,956-case campaign on `8a72ba6` included 190 `fsync`/`fsync` and eight `unlink`/`unlink` cases; both recovery orders passed. The hosted workflow passed the corresponding selected checks on ext4. Arbitrary combinations and physical power loss remain outside the model.
- [x] Extend the paired-sync model to [resolved publication ancestors](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md#paired-failures-at-publication-ancestors). A clean 1,606-case campaign on `1d9cac3` included 640 pairs following an ancestor sync error and both recovery orders; a hosted V3 subset passed on ext4. These are observed syscall paths, not all possible failures or physical power loss.
- [x] Inject actual filesystem errors into V2/V3 atomic batches on both writable paths. A clean [248-case campaign](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md#atomic-batches-under-returned-errors) on `bc1d325` found only complete-batch or prior-state recovery, including 36 complete batches after errors. It does not model a partial successful syscall or physical power loss.
- [x] Inject returned `EINTR` into [2,742 observed filesystem calls](INTERRUPTED_FILESYSTEM_CALLS_2026_11_06.md) on a hosted ext4 runner. Both recovery orders passed for synchronization, data, read, open and namespace paths; the resulting success and error outcomes are retained. This is a synthetic returned errno, not a delivered signal or physical power loss.
- [x] Extend the observed-call matrix to [metadata, path resolution and lock/descriptor calls](METADATA_LOCK_FAULTS_2026_11_06.md). All 3,732 injected EIO/EINTR cases passed recovery and preservation checks; successful outcomes include fixture metadata queries and lock-release calls. This does not exhaust failure-only paths or physical faults.
- [x] Inject actual witness-write errors while four independent writers run. A clean [320-case campaign](CONCURRENT_WITNESS_EIO_2026_11_06.md) on `5cecd1a` recovered all 428 observed acknowledgements and checked exact failed-write outcomes through both recovery paths. These are sampled thread schedules and returned errors, not partial syscalls or physical power loss.
- [x] Extend the concurrent campaign to actual source-log synchronization errors as well as witness errors. A clean [640-case campaign](CONCURRENT_WITNESS_EIO_2026_11_06.md#concurrent-log-synchronization-errors) on `6663651` recovered all 944 observed acknowledgements and checked the identity of each recovered failed write through both paths. These cases sample returned errors on the running OS, not partial successful syscalls or power loss.
- [x] Exercise [concurrent two-key transactions under witness and log-sync errors](CONCURRENT_WITNESS_EIO_2026_11_06.md#concurrent-two-key-transactions). In 640 EIO cases all 1,091 observed acknowledgements recovered intact; failed calls recovered only as complete pairs or not at all. A separate 64-case EINTR run recovered 16,384 successful transactions. These are synthetic returned errors, not physical faults.
- [x] Retry an interrupted V3 witness replacement without skipping synchronization. A [before/after concurrent interruption check](WITNESS_INTERRUPTION_RETRY_2026_11_06.md) recovered all 4,096 writes in the 16 post-fix V3 witness cases; paired later-sync EIO and ordinary EIO cases still returned errors. These synthetic errno checks do not establish physical power-loss behavior.
- [x] Retry interrupted witness metadata reads while preserving failure handling for other errors. A [176-case before/after check](WITNESS_INTERRUPTION_RETRY_2026_11_06.md#interrupted-witness-reads) passed all selected interrupted calls after the fix; another 176 injected EIOs still returned errors. The fixture did not exercise every possible syscall or physical failure.
- [x] Check a [completed sync reported as interrupted, followed by a successful or failed retry](SYNC_INTERRUPTION_2026_11_14.md) for V2/V3 and both writable paths. Stable and minimum supported Rust each passed 48 cases; uncertain failures blocked further handle access. These selected synthetic faults do not establish physical power-loss behavior.
- [x] Preserve synthetic short-write and interrupted-sync fixtures on unexpected failures. The hosted workflow archives retained fixtures with V3 witness metadata; success removes each fixture. An injected local failure and archive/restore check preserved the witness xattr. A runner or host that disappears before artifact upload can still lose this evidence.
- [x] Check concurrent backup cuts against four independent writers on V2/V3 and both writable backends. A [20-run campaign](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md) verified 960 restored backups, atomic key pairs and acknowledged-write bounds. This samples schedules rather than proving all interleavings.
- [x] Fix a shared file cursor in retained backups. [Concurrent backup validation](../benchmarks/results/2026-11-19-positional-retained-backup/README.md) exercises independent read positions, full staged digest checks, and restore of every captured copy.
- [x] Bind full-log backup staging to the copied length and digest. A regression substitutes a valid same-length artifact and confirms pre-publication rejection, source preservation and successful clean restore. Backup verification and nonempty restore readback use one bounded stream for record and digest verification, checked by a multi-buffer read-count regression.
- [x] Admit full-log restore against a caller-selected output log byte ceiling before record verification and destination staging. Exact-limit and rejection tests cover witnessed and legacy backups, the synthesized empty-restore header, and a backup with a valid outer hash and damaged record. The bounded path retains the existing pre-publication and unknown-outcome classifications.
- [x] Admit full-log backup and restore against independent output-size and
  logical scan ceilings. Tests cover exact admission before staging on
  both writable stores, V2/V3 and legacy recovery, corruption in an admitted
  backup, the generated empty-restore header, and uncertain publication.
- [x] Verify format upgrades in one staged record pass under independent
  output-size and scan ceilings. The parser hashes the copied bytes and
  checks the generated header before witness installation. Tests cover
  exact admission for legacy and witnessed sources, same-length
  substitution of a valid header or record, and uncertain directory sync.
- [x] Add a backup/restore reference-map fuzzer covering mixed mutations, checkpoints and source writes after the backup. A [5,048-input campaign](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md) on `373b00a` completed without a finding; its generated input limit reached 22 bytes, so longer checked-in seeds were added afterward. The model is serial and does not exercise physical faults.
- [x] Run the backup model with 98-byte starting inputs and the same maximum input length. A [5,182-input address-sanitized campaign](BACKUP_AND_FILESYSTEM_FAILURES_2026_11_06.md#backup-reference-model-fuzzing) on `b067750` completed without a finding. It remains a finite serial campaign without physical fault injection.
- [x] Repeat both file-size suites five times in release mode: all [380 scenarios](../benchmarks/results/2026-11-06-kernel-file-limit-stress.json) passed on `4aa2c91`. The first combined [hosted CI run](https://github.com/Eta06/EMDA-DB/actions/runs/42143868680) failed Rust 1.85 Clippy on a test helper; the helper was rewritten and both supported toolchains passed local Clippy and the affected tests.
- [x] Address a [GitHub optimized-suite failure](https://github.com/Eta06/EMDA-DB/actions/runs/42138486912) where a private retired-stage fixture was skipped instead of immediately cleaned. A held retired lock reproduces that skip; the two single-stage recovery tests now retry only a no-progress skip or transient busy error for a bounded time, and still require eventual cleanup. The exact source of the observed transient lock was not captured. Production cleanup behavior is unchanged.
- [x] Address a [second optimized-suite failure](https://github.com/Eta06/EMDA-DB/actions/runs/42139580411) in a fixture with two deliberately unsafe stages and one temporarily busy stage. The test now holds that lock during the retry, requires eventual removal of the busy stage, and checks that the two unsafe entries remain unchanged. A persistent skip still fails; the exact source of the observed CI lock was not captured.
- [x] Reject an existing zero-byte unwitnessed log instead of accepting it as legacy after interrupted initialization or possible data loss. An explicit upgrade copies an independently verified empty legacy source into a new witnessed store; a validated zero-byte legacy backup restores into a witnessed empty store. Tests cover every V2/V3 header prefix, source locks and metadata, existing destinations, nonempty legacy rejection, an injected metadata failure and simulated V2 fallback. Process-kill tests cover five actual initialization boundaries and six new empty-restore boundaries as well as staging/publication; the backup and rejected log remain unchanged, and fully witnessed results reopen. These checks do not establish physical power-loss behavior.
- [x] Treat a dangling `commit.state` symlink as an existing witness entry, so it cannot make a missing log initialize or make a nonempty legacy log silently bypass a witness. Tests also verify that explicit empty-legacy upgrade rejects the entry without changing the source.
- [x] Record [empty-log recovery fuzzing, process-level stress and paired reopen measurements](EMPTY_RECOVERY_COMPARISON_2026_11_04.md), including the earlier failing regression, the test-lock races observed during repeated parallel suites, raw samples and VM-noise limitations. Physical power loss and off-host recovery remain deferred separately.
- [x] Synchronize every resolved destination-directory ancestor after backup, restore, upgrade, explicit checkpoint/rollover and separate-copy compaction publication. Injected ancestor failures report uncertain publication and preserve the source. Short [managed-checkpoint and backup/restore fuzz runs](../benchmarks/results/2026-11-04-publication-ancestry-fuzz.json) exercised 4,435 and 13,309 inputs on revision `db6d25e`. Symlink alias directories are not synchronized; callers must pre-sync aliases or use canonical paths. Filesystem/device behavior and physical power-loss testing remain open.
- [x] Exercise process termination during synchronized compaction staging and after publication before parent-directory sync. The latter establishes only what remains visible on the running OS, not what survives a physical power failure.
- [x] Explicitly release privately owned compaction staging-store locks before reopening or publication; a duplicated descriptor regression test and repeated release-suite runs cover the handoff.
- [x] Exercise process termination after backup and restore staging is synchronized and immediately after their publication. Verify the source/backup and the resulting copy or retry on the still-running OS; physical power failure remains untested.
- [x] Run V2 backup, restore and upgrade construction and witness interruption tests on macOS. [The macOS and Linux evidence](../benchmarks/results/2026-11-23-restore-lock-sync/README.md) also verifies that restore synchronizes its staged lock before publication and leaves the destination absent if the lock sync returns an error.
- [x] Bind restore and upgrade witnesses to the verified staged log length and install V3 metadata through the verified descriptor. [The staged-log regression and Linux sync campaign](../benchmarks/results/2026-11-23-verified-restore-file/README.md) check changed lengths and file identities, publication refusal, source preservation, and recovery after returned synchronization faults.
- [x] Exercise process termination at upgrade staging and publication for persistent V2 and V3 sources, and inject parent-directory sync failure. These process-level tests do not establish power-loss safety.
- [x] Exercise process termination at checkpoint staging and publication, including cooperative cleanup while the operation is active and after it exits. This is not a physical power-loss test.
- [x] Verify the fork/exec lifecycle for store and checkpoint-view locks. [Shared-lock tests](../benchmarks/results/2026-11-19-shared-store-lock/README.md) check that normal close by the final in-process owner releases the lock even while a child retains an inherited descriptor. Separately executed contenders are excluded while an owner is active. If the acquiring process is killed, the inherited descriptor can retain the lock until the child calls `exec` or exits. A child must not use an inherited store or view after `fork`.
- [x] Add a persistent V3 fixture covering ordinary records, an atomic batch, deletion and a transaction. Verify opening without rewriting the fixture, subsequent writes and rejection of missing/corrupt metadata.
- [x] Extend concurrent histories and recovery beyond short runs. The
  [cross-platform campaigns](LONG_TRANSACTION_SERIAL_2026_11_06.md#cross-platform-1024-window-runs)
  cover both ordinary and checkpoint writers, capped and uncapped chains,
  and V2/V3. Across the short and chained models, 243,712 attempted calls
  passed the serial-history checks and 19,456 reopens verified the state.
  The [deadline model](TRANSACTION_DEADLINE_MODEL_2026_11_06.md) separately
  checks confirmed expiries and recovery. The persistent V2 and V3
  fixtures are joined by a [standalone retained fixture](../tests/fixtures/README.md)
  that checks byte preservation and continued writes on both platforms.
  These campaigns sample schedules and use clean reopens.
- [x] Combine point- and range-reading transactions with deletion, insertion, compare-exchange, batch and direct reads in the same real-time serial model. [Two 4,096-history runs](MIXED_TRANSACTION_HISTORY_2026_11_14.md) passed on tmpfs and the workspace overlay, rotating V2/V3, both writers and transaction modes, with both recovery paths checked. These are finite clean-reopen schedules, not crash or physical power-loss tests; broader history coverage remains open above.
- [x] Repeat the mixed transaction model after V3 checkpoint view sharing: [8,192 histories](../benchmarks/results/2026-11-14-shared-view-concurrent-histories.json) passed across tmpfs and workspace overlay on `5672d37`, including both recovery paths. The same record includes document histories; both models sample clean-reopen schedules and leave broader failures and interleavings open.
- [x] Add a serial-history model for concurrent deletion, reinsertion, missing-key and value-conditional compare-exchanges, an ordered atomic batch and reads on V2/V3 and both writable paths. Reopen each history through both recovery paths; negative controls reject a fractured batch and an impossible conditional success. A [4,096-history campaign](../benchmarks/results/2026-11-06-delete-reinsert-model.json) on `fa39905` checked 36,864 concurrent operations and 8,192 recoveries, with 3,414 successful and 4,778 unsuccessful conditional updates. These finite histories do not exhaust schedules or establish crash or power-loss safety.
- [x] Extend concurrent transaction coverage with four writers and two live readers checking atomic balances and per-writer progress on V2/V3 and both writable paths. Two [20-run campaigns](LONG_TRANSACTION_HISTORY_2026_11_06.md) on `327978c` checked 40,960 committed transfers and 2,923,836 reader snapshots across tmpfs and a workspace overlay, with recovery through both paths. This checks invariants over sampled schedules; it is not an exhaustive serializability proof or physical crash test.
- [x] Compose successive [concurrent key-value histories](LONG_SERIAL_HISTORY_2026_11_06.md) across repeated reopens. Ten 256-window runs per V2/V3 and writer configuration checked 92,160 operations and 2,560 recoveries against real-time-respecting serial models. The bounded windows sample schedules and do not inject crashes or physical power failures.
- [x] Compose [mixed transaction, batch and direct-operation histories](LONG_TRANSACTION_SERIAL_2026_11_06.md) across repeated reopens. Ten 256-window runs per V2/V3 and capped/uncapped ordinary-writer configuration checked 112,640 operations and 2,560 recoveries. Most transaction attempts conflicted in this deliberate no-retry workload; checkpoint-backed writers, expired deadlines and injected failures are outside this model.
- [x] Add a separate [checkpoint-writer transaction history](LONG_TRANSACTION_SERIAL_2026_11_06.md#checkpoint-backed-writer): ten 256-window runs per V2/V3 and capped/uncapped configuration checked 61,440 operations and 2,560 recoveries. Its workload differs from the ordinary-writer model, and it does not cover expired deadlines, injected faults or every schedule.
- [x] Check actual [deadline races against a serial model](TRANSACTION_DEADLINE_MODEL_2026_11_06.md) on both writable backends and recovery paths. A 1,024-history run included 2,575 confirmed expiries, 1,235 after staging, without treating operation errors as confirmed aborts. The finite model does not inject I/O faults or process crashes.
- [x] Run four additional [three-minute recovery and document model campaigns](EXTENDED_RECOVERY_FUZZ_2026_11_05.md) on `4a2df54`: 329,520 generated executions without a finding. These finite serial campaigns are not exhaustive.
- [x] Extend recovery fuzzing with additional targets, malformed inputs, longer campaigns and replayable regression cases. The [writable retained recovery campaign](../benchmarks/results/2026-11-24-retained-recovery-fuzz/README.md) ran 385,675 AddressSanitizer executions on Linux ARM64, with deterministic fixture and model checks on macOS and Linux. The 363,780-input local recovery run is recorded in `benchmarks/results/2026-11-04-foundation-fuzz.json`; the historical checkpoint reader was included in `benchmarks/results/2026-11-03-checkpoint-view-fuzz.json`, and interleaved read-set histories in `benchmarks/results/2026-11-03-read-set-fuzz.json`. A further 18,084-input [model run](../benchmarks/results/2026-11-04-deadline-fuzz.json) includes deadline-enabled modes with unexpired deadlines; it does not model deadline races. The [recovered-view and replay-parser runs](../benchmarks/results/2026-11-04-recovered-view-fuzz.json) exercised 78,981 and 132,364 inputs respectively. These runs are not exhaustive.
- [x] Check point reads, ordered scan results and reopening for accepted recovery-fuzzer inputs. An address-sanitized [230,356-input run](LONG_RECOVERY_FUZZ_2026_11_06.md#recovered-value-and-reopen-checks) completed without a finding. It is serial and does not model I/O failures or power loss.
- [x] Strengthen the two recovery fuzzers to stop on unclassified errors and add tested long valid V2/V3 log and checkpoint-tail seeds. A [180-second campaign per target](LONG_RECOVERY_FUZZ_2026_11_06.md) exercised 81,011 inputs with address sanitizer; logs and resulting corpora are retained. This remains finite serial fuzzing, without actual I/O faults or physical power loss.
- [x] Repeat the two [recovery fuzzers after the witness changes](LONG_RECOVERY_FUZZ_2026_11_06.md#post-witness-retry-run), using separately built address-sanitized binaries. The 90-second campaigns completed 44,608 inputs without a finding; logs and corpora are retained. This does not exhaust malformed inputs or inject hardware failures.
- [x] Add a staged-cleanup reference model covering malformed and valid markers, unexpected payloads, symlinks, unrelated files and repeat cleanup. A [64,687-input local campaign](../benchmarks/results/2026-11-06-staging-cleanup-fuzz.json) completed with address sanitizer on `298005a`; a scheduled CI shard repeats a short run. This does not simulate sync failures, noncooperating mutation or physical power loss.
- [x] Measure memory, I/O and recovery behavior under workloads representative of the intended deployment. The [200,000-key index comparison](WRITABLE_INDEX_RESOURCE_COMPARISON_2026_11_04.md) and [one-million-key concurrent-write and repeated-restart comparison against SQLite](SQLITE_RESTART_RESOURCES_2026_11_06.md) record process RSS, I/O and verification. A [cache-advice follow-up](FILE_CACHE_RECOVERY_2026_11_06.md) records observed I/O and interference. These synthetic local workloads do not establish memory or recovery bounds, independently cold caches, production representativeness or a comprehensive ranking.
  The [R1 reference deployment](REFERENCE_DEPLOYMENT.md) defines the
  intended configuration concretely: one worker process, a managed
  retained catalog of 1,048,576 keys under a 512 MiB quota, mixed reads
  and synchronized batches, and rotation driven by suffix occupancy. On
  macOS APFS with a warm cache, [six trials and six kill drills](../benchmarks/results/2026-11-26-reference-deployment-r1/README.md)
  measured worker RSS of 9.7 to 11.5 MB and a catalog peak of about
  237 MB. They also measured device writes per batch and per rotation,
  and restart in 103 to 167 ms at 3.1 to 6.2 MB. Every acknowledged batch
  survived every kill. Three trials had unexplained write stalls of more
  than a second. These are reference results, not production
  measurements. Cold caches, Linux and several databases per host remain
  unmeasured.
- [x] Stream put/delete and atomic-batch values through a 64 KiB replay buffer and check record/value checksums, multi-buffer corruption, short reads, ordered batch quotas and witness boundaries. Up to 1,024 child keys are retained until a batch validates; the live index and total memory remain outside that bound. Small local macOS warm-cache comparisons for [individual puts](../benchmarks/results/2026-11-15-replay-streaming-macos-local.json) and [batches](../benchmarks/results/2026-11-15-batch-replay-macos-local.json) record samples and limitations; they are not Linux, cold-cache, total-memory or competitor comparisons. V3 targeted Linux tests exist; broader runtime fault campaigns remain open.
- [x] Measure [1, 10 and 100 simultaneously open databases](MULTI_STORE_RESOURCES_2026_11_14.md) on the ordinary and checkpoint-backed paths and SQLite. The checkpoint path used less sampled process RSS but more descriptors per database in this warm-cache fixture. This is not a production workload, total-memory quota, isolation or scale-to-zero demonstration; the broader measurement item remains open above.
- [x] Release [validation-only checkpoint-view descriptors](CHECKPOINT_VIEW_DESCRIPTORS_2026_11_14.md) while keeping the writable witness and identity checks. A paired V3 run reduced descriptors from 804 to 604 across 100 open checkpoint stores; fault, recovery, descriptor-exhaustion and model checks passed. This is not a total project resource limit or a physical power-loss test.
- [x] [Share the V3 checkpoint writer's log handle with its metadata witness](CHECKPOINT_SHARED_WITNESS_2026_11_14.md), retaining full synchronization and checking handle lifetime. A paired 100-store run reduced descriptors from 604 to 504; transaction, failure, recovery and fuzz checks are recorded. V2 remains on its prior path, and total resource limits and physical power-loss testing remain open.
- [x] [Share the validated V3 checkpoint view's log handle](CHECKPOINT_SHARED_VIEW_2026_11_14.md) when log and file identities match, retaining an independent view on uncertainty. Two paired 100-store runs reduced descriptor totals from 504 to 404; focused lifetime, recovery, injected-error and fuzz checks are recorded. Timings varied, and the broader resource, recovery and physical-failure items remain open.
- [x] Repeat the [100-store resource comparison with SQLite](CURRENT_MULTI_STORE_SQLITE_2026_11_14.md) on the current engine, including a repeat and noise data. SQLite used 304 descriptors versus 404 for the prototype checkpoint path; timing results varied and the broader representative-workload comparison remains open.
- [x] Measure [four-writer clean restarts on 200,000- and 1,000,000-key fixtures](CONCURRENT_RESTART_RESOURCES_2026_11_06.md) on both writable paths, verifying all 2,048 successful workload writes after the last reopen and sampled base/suffix values. These warm-cache VM runs do not establish cold-cache, crash, production-resource or independent-machine behavior; the broader representative-workload item remains open.
- [x] Repeat the large-fixture workload with [SQLite WAL/FULL alongside both prototype paths](SQLITE_RESTART_RESOURCES_2026_11_06.md), checking all 2,048 workload values after clean reopen and recording p99.9 and VM telemetry. The open/integrity operations differ, and broader competitor, cold-cache and crash coverage remains open.
- [x] Request [cache eviction only for disposable fixture files](FILE_CACHE_RECOVERY_2026_11_06.md) before large clean-restart runs and record kernel read accounting, two noisy runs and a repeat after clearing our interrupted fixture's cache pages. The advisory hint does not establish a cold physical device or bound recovery time.
- [x] After the remaining local priority 0 and 1 exit criteria are met, repeat comparable workloads against SQLite, PostgreSQL and other suitable alternatives, building on the existing [ten-engine local baseline](LOCAL_COMPARISON_2026_11_03.md). Report semantics, durability settings, latency distributions, concurrency, recovery and resource use; do not claim a universal performance win. Physical power-loss and off-host checks remain deferred separately.
  The [2026-11-26 comparison](../benchmarks/results/2026-11-26-transaction-engine-comparison/README.md)
  reran serializable two-key transactions on one macOS host against SQLite
  and PostgreSQL 17, with full device flushes on every engine. It reports
  isolation and conflict semantics, durability settings, p50 and p99,
  1 and 8 clients on disjoint and shared keys, reopen or crash-recovery
  time and resident memory. Every run verified its final counters.
  PostgreSQL scaled further with disjoint clients, SQLite never conflicted,
  and EMDA was slower with one client. MongoDB is not installed on this
  host, so the [100,000-key comparisons](100K_ENGINE_COMPARISON_2026_11_06.md)
  and [crash fixtures](LARGE_CROSS_ENGINE_CRASH_2026_11_06.md) remain its
  most recent evidence; large-scale recovery against SQLite is in the
  [one-million-key comparison](SQLITE_RESTART_RESOURCES_2026_11_06.md).
  This is local evidence, not a ranking or a production measurement.
- [x] Run a [96-run current-revision local comparison](FOUNDATION_ENGINE_COMPARISON_2026_11_06.md) against SQLite, PostgreSQL and MongoDB with durable settings and retained noise telemetry. It covers small warm-cache byte-key workloads, not the remaining large-data, concurrency, recovery and broader-engine exit evidence.
- [x] Repeat four-client mixed and write-only measurements with [100,000 initialized keys](100K_ENGINE_COMPARISON_2026_11_06.md) against SQLite, PostgreSQL and MongoDB. All 16 runs completed; SQLite retained lower sampled median write latency. Two runs per configuration on a shared VM do not establish general rankings, cold recovery or total resource bounds.
- [x] Repeat a [small process-crash check](CROSS_ENGINE_PROCESS_CRASH_2026_11_06.md) across the prototype and ten comparison configurations with fresh data. All 22 runs recovered the expected acknowledged inserts, updates and deletes. The pilot's missing FoundationDB library and successful retry are retained. This is not a recovery-speed, concurrent-crash, physical-power-loss or off-host-restore test.
- [x] Check [100,000-key process-crash fixtures](LARGE_CROSS_ENGINE_CRASH_2026_11_06.md) for the prototype, SQLite, PostgreSQL and MongoDB. Two fresh runs each verified all 800,000 seeded values and every later value or deletion. Restart readiness and resource samples use different scopes; VM interference, in-flight crashes and physical power loss remain outside the check.
- [x] Audit write acknowledgement, unknown outcomes, corruption handling and compatibility limitations against the storage contract for the milestone.
  An audit at `17420745` corrected the budget section, which still said
  automatic checkpoints were refused under a budget. It also added the
  classified budget outcomes and the checkpoint-backed retired-history
  limit. Contract alignment remains a standing obligation for every behavior
  change. The [service follow-up](STORAGE_TRANSACTION_CONTRACT.md#identifying-transaction-conflicts)
  records Harbor admission, forwarding and storage handoff boundaries. The Steps 1–3 milestone
  audit on 2026-11-26 compared the contract with the behavior changes
  since `01b5b048`:
  - pipelined `Store` transactions (`01895952`) and read-only transactions
    off that path (`8b32ba47`) were already described;
  - retained rotation jobs (`45e457c6`) were already described;
  - the new `suffix_usage` is now described;
  - the atomic-write paragraph still listed every transaction as an
    exclusive writer, although only transactions under live-key limits
    are. It is corrected, and a [regression](../src/store/pipelined_commit_tests.rs)
    checks that a disjoint transaction queues behind a pending increment
    while one that read its key conflicts after it publishes.
- [x] Distinguish directly returned pre-commit transaction conflicts from other `WouldBlock` errors using `is_transaction_conflict`. Checks cover ordinary, checkpoint and document transactions, callback and admission errors, and injected `WouldBlock` synchronization failures whose writes can later recover. The marker does not classify every failure or roll back callback side effects.
- [x] Record [read-set fuzzing and a local transaction comparison](TRANSACTION_CONFLICT_SAFETY_2026_11_14.md) after adding conflict markers. The finite model and small, noisy SQLite comparison do not establish exhaustive correctness or a general speed ranking.
- [x] Add opt-in structured transaction outcomes for both writable stores and
  the document transaction interface, distinguishing callback/staging errors,
  engine rejection, cancellation, expiry and uncertain commit outcomes.
  Selected V2/V3 append and synchronization failures, cancellation races and
  automatic rollover are covered. External callback effects are not rolled
  back, and panics do not return a classified result.
- [x] Distinguish configured log and key-limit rejections from errors after
  submission on the detailed transaction paths. Checkpoint maintenance can
  have independent effects; ordinary coordinator failures may still be
  conservatively unknown before append. [Local fault, contention and
  performance evidence](TRANSACTION_SUBMISSION_BOUNDARY_2026_11_14.md)
  records the scope and remaining uncertainty.
- [x] Check [160 injected concurrent filesystem-fault cases and 160
  process-kill cases](DETAILED_TRANSACTION_OUTCOMES_2026_11_14.md) with the
  new interface, plus 8,192 mixed concurrent histories across overlay and
  tmpfs. The checks are finite
  and do not establish physical power-loss behavior or an off-host restore.
- [x] Add opt-in structured outcomes to direct key-value puts, deletes,
  compare-exchange, integer increments and batches on both writable paths,
  including checkpoint conditional batches. A rejected call says nothing
  about an earlier uncertain write, and ordinary coordinator failures can
  remain conservatively unknown before append. [Local fault, process-kill and
  performance evidence](DIRECT_MUTATION_OUTCOMES_2026_11_14.md) records the
  scope and remaining uncertainty.
- [x] Add opt-in backup and restore publication classifications. A pre-existing
  destination or staging remnants can still exist; unknown publication needs
  inspection, and neither result establishes an independent off-host backup.
  [Selected filesystem-fault and concurrent-writer checks](BACKUP_PUBLICATION_OUTCOMES_2026_11_14.md)
  record the outcomes and their limits.
- [x] Add publication classifications for independent checkpoint copies on
  both writable paths. A successful digest still needs separately trusted
  metadata; an uncertain failure does not return it. [Selected fault and
  concurrency checks](COPY_PUBLICATION_OUTCOMES_2026_11_14.md) record scope.
- [x] Add publication classifications for separate compacted copies on both
  writable paths. The checkpoint-backed copy returns its separately trusted
  digest only on success; compact-and-replace remains a distinct operation.
  [Selected fault checks](COPY_PUBLICATION_OUTCOMES_2026_11_14.md) record scope.
- [x] Add publication classifications for format and legacy-copy upgrades.
  The empty legacy variant requires independent confirmation of intended
  emptiness and may create a source lock file even on failure. [Local fault
  checks](UPGRADE_PUBLICATION_OUTCOMES_2026_11_14.md) record the tested scope.
  A [separate campaign](LEGACY_UPGRADE_FAILURES_2026_11_14.md) checks legacy
  source and witness preservation under selected returned errors.
- [x] Add publication classifications for unmanaged checkpoint rollover. A
  post-publication failure leaves the old view selected and returns no digest;
  managed rollover remains a distinct operation.
  [Selected fault checks](ROLLOVER_PUBLICATION_OUTCOMES_2026_11_14.md) record
  the tested scope.
- [x] Distinguish checkpoint and selection publication failures in an opt-in
  managed-rollover API. Selection-publication failures require recovery; these
  classifications do not establish store health or cleanup. [Selected fault
  checks](MANAGED_ROLLOVER_OUTCOMES_2026_11_14.md) record the tested scope.
  A [suffix campaign](MANAGED_ROLLOVER_SUFFIX_FAILURES_2026_11_14.md) checks
  recovery of an acknowledged write made after the previous checkpoint.
  [Follow-up checks](MANAGED_ROLLOVER_MODEL_2026_11_14.md) cover disabled
  handles and a short randomized managed-rollover model with replayable corpus.
- [x] Add opt-in classifications for the consuming ordinary and checkpoint
  compaction handoffs. Candidate and exchange failures remain conservative;
  the original handle is consumed even when the method returns an error.
  [Boundary checks](HANDOFF_OUTCOMES_2026_11_14.md) record the tested scope.
  A [filesystem-fault campaign](HANDOFF_FILESYSTEM_FAILURES_2026_11_14.md)
  checks selected returned errors and recovery of both visible copies.
- [x] Add opt-in publication and exchange classifications for guarded
  online compaction. Concurrent callbacks can change the source while a
  candidate is prepared; an exchange-uncertain failure disables the handle.
  [Boundary checks](ONLINE_HANDOFF_OUTCOMES_2026_11_14.md) record the scope.
  A [filesystem-fault campaign](ONLINE_HANDOFF_FILESYSTEM_FAILURES_2026_11_14.md)
  checks both visible paths and disabled handles under selected returned errors.
  A short [reference-model campaign](ONLINE_HANDOFF_MODEL_2026_11_14.md)
  mixes successful handoffs, rejected destinations and invalid options.
- [x] Add opt-in handoff classifications to online reclamation while
  preserving its separate post-handoff cleanup failure. [Boundary and model
  checks](ONLINE_RECLAMATION_OUTCOMES_2026_11_14.md) and a [filesystem-fault
  campaign](ONLINE_RECLAMATION_OUTCOMES_2026_11_14.md#returned-filesystem-errors)
  record the scope and limits. A [follow-up](ONLINE_RECLAMATION_OUTCOMES_2026_11_14.md#cleanup-after-returned-errors)
  checks scoped cleanup after the injected errors have stopped.
- [x] Classify automatic-checkpoint configuration publication for first
  enable, re-enable and disable. A pre-publication classification does not
  certify handle health. [Recovery and fault checks](AUTOMATIC_CONFIGURATION_OUTCOMES_2026_11_14.md)
  retain their coverage and limitations. A [concurrent configuration test](AUTOMATIC_CONFIGURATION_OUTCOMES_2026_11_14.md#concurrent-configuration-and-atomic-batches)
  checks scans, atomic batches, forced automatic rollover and reopening under
  sampled schedules. A coordinated [concurrent failure check](AUTOMATIC_CONFIGURATION_OUTCOMES_2026_11_14.md#concurrent-configuration-and-atomic-batches)
  checks rejection of a writer started while configuration holds the lock.
  A short [reference-model campaign](AUTOMATIC_CONFIGURATION_OUTCOMES_2026_11_14.md#automatic-checkpoint-reference-model)
  mixes detailed configuration calls with writes, snapshots and rollovers; a
  longer follow-up and two 41-operation fixed histories are retained there.
- [x] Add structured outcomes to common document insert, replace, conditional
  update, delete and atomic bulk calls. Both writable paths use the existing
  conservative transaction; an unknown outcome still needs reconciliation.
  [Local failure and comparison evidence](DOCUMENT_MUTATION_OUTCOMES_2026_11_14.md)
  records the checked boundaries and limitations.
- [x] Classify ordinary group-commit admission and other failures before queue
  insertion as rejected for the current detailed mutation or transaction.
  A queued request remains unknown on failure; independent earlier writes may
  still be uncertain, and rejection does not establish store health. [Local
  concurrency and performance evidence](COORDINATOR_ADMISSION_OUTCOMES_2026_11_14.md)
  records the scope.
- [x] Specify structured outcomes for other maintenance publications and
  refine safe classifications where further boundaries can be proven.
  Existing error types are unchanged and unknown outcomes cannot be retried
  solely from error kind.
  Detailed ordinary full-log open distinguishes failure before a tail
  witness update, an uncertain update, and a completed update followed by
  an open failure. It preserves the underlying I/O error and the existing
  adoption order. See the [storage contract](STORAGE_TRANSACTION_CONTRACT.md).
  Detailed explicit and managed checkpoint opens use the same witness
  outcomes. Configuration validation and managed selection synchronization
  still complete before tail adoption.
  Managed and authority-backed retained stores classify removal attempts
  through `reclaim_inactive_detailed`, including removals during resumed
  cleanup. Authorized retained catalogs also expose
  `reclaim_inactive_with_outcome` to report fence confirmation independently
  of removal and to identify an unconfirmed fence that requires reopening.
  Managed checkpoint selection now distinguishes failed staging from an
  attempted rename in manual rollover and offline rebuild. Live manual
  and automatic rollover preserve the prior writable view if selection
  staging fails. Failure after the rename attempt still requires reopening.
  Detailed retained rotation distinguishes successor slot publication from
  local selection replacement or an independent authority update. The
  [Linux sync fault traces](../benchmarks/results/2026-11-24-retained-rotation-outcomes/README.md)
  and authority tests verify the previous or successor generation and
  acknowledged writes after each affected publication boundary.
  `OnlineCheckpointStore::set_disk_budget_detailed` classifies disk-budget
  installs, limit changes and removals. A refusal before the record changes
  is `NotPublished` and leaves the handle healthy. A failure at or after the
  rename or unlink is `OutcomeUnknown`. An uncertain install or limit
  change fences the handle until reopen. An uncertain removal keeps the old
  budget enforced. [Tests](../src/checkpoint_store/online/tests/budget_outcomes.rs)
  inject a directory sync failure after each publication and check the
  record a reopen loads. `set_disk_budget` returns the same errors as before.
  `reconcile_disk_budget_detailed` classifies the idle-record publication.
  After an uncertain write it keeps the charge, which is safe because the
  record is written only once nothing charged remains, and a retry clears
  it. With these, every public maintenance call on `Store`, both online
  stores, `CheckpointStore`, automatic checkpoint configuration, retained
  catalogs and backups that publishes a file has a classified form. The
  basic calls are wrappers that return the same errors.
- [x] Inject errors during pending-tail witness updates and sync through
  ordinary, full bounded and suffix bounded managed rebuilds. Both witness
  formats report uncertain tail adoption, preserve the old checkpoint
  selection, and recover the complete log before a verified clean retry.
  The [Linux campaign](../scripts/check_rebuild_witness_faults.py) runs in CI.
- [x] Add opt-in generic staging-cleanup outcomes distinguishing calls that
  began no removals from failures after removal may have started. The result
  does not certify directory durability, cleanup, source health or a backup.
- [x] Expose the same outcomes through the separate scoped retired-stage
  cleanup API. Tests check parent-lock contention and failed verification
  before removal, synchronization failure with only a marker present, and
  both parent sync boundaries after removal has begun. The ordinary cleanup
  method still returns its original I/O error to existing callers.
- [x] Make ordinary retired-store removal synchronize the staged move before
  the first unlink and data-file removal before unlinking the lock. The
  [Linux ext4 campaign](../benchmarks/results/2026-11-23-online-reclamation-order/README.md)
  verifies the new failure boundaries on V2 and V3 starting stores.
- [x] Publish ordinary retired-store markers only after the complete marker
  is synchronized. The [process-kill and Linux namespace fault evidence](../benchmarks/results/2026-11-23-ordinary-retirement-marker/README.md)
  verifies isolated preparation cleanup and preservation of the named previous
  copy when marker publication fails.
- [x] Add opt-in structured outcomes for offline managed-selection rebuild,
  including the limited variant. The result distinguishes checkpoint and
  selection publication attempts; full-log recovery can still adopt an
  unacknowledged complete tail before publication, and callers must coordinate
  other writers after the rebuild releases its lock. [Recovery and fault
  evidence](MANAGED_REBUILD_OUTCOMES_2026_11_14.md) includes acknowledged
  suffixes, finite model fuzzing and independently verified syscall errors.
- [x] Kill detailed rebuild processes at checkpoint publication and two
  selection-publication points. [Six hundred local cases](../benchmarks/results/2026-11-14-managed-rebuild-crashes.json)
  check V2/V3, existing and absent selections, acknowledged suffixes, cleanup,
  two recovery paths and local backup restoration. These running-OS process
  terminations do not establish physical power-loss behavior.

## Priority 1: durable storage and core operations

- [x] Admit a trusted-checkpoint rebuild under a live-key byte cap starting
  from the authenticated base and applying to every suffix state. Count and
  spill-read caps compose with the byte cap. Tests cover an oversized base,
  an intermediate batch peak, unchanged witness and selection on rejection,
  and a byte-identical rebuild at the exact limit. Use full-log rebuild to
  enforce a byte cap on history before the base.
- [x] Bound cumulative trusted-checkpoint reads during suffix rebuild. The
  two-block regression covers both digest passes, alternating lookup
  misses, buffer reuse, and ordered emission. A one-byte shortage leaves
  the active selection and commit witness intact.
- [x] Reserve source-log reads before starting full-log or trusted-base
  rebuild. The cap includes the recheck after checkpoint publication.
  Exact-limit tests verify the output and preserve the source and witness
  when a reservation is one byte short.
- [x] Admit the exact encoded output size before the bounded rebuild's
  final spill merge. Both output verification passes use that file-size
  ceiling. Earlier replay and intermediate spills retain their own limits.

- [x] Add an explicit on-disk index checkpoint verified against a separately trusted digest and suffix replay, with historical peak accounting and fail-closed corruption/format checks. The checkpoint is a derived plaintext file, not a backup or a security boundary when its digest is attacker-controlled.
- [x] Verify checkpoint files through independent positional reads and reuse bounded key buffers. The [nested-scan regression and Linux ARM64 measurements](../benchmarks/results/2026-11-22-checkpoint-verifier-buffers/README.md) confirm independent cursor positions, one fewer allocation per scanned entry, and the same index read-byte totals.
- [x] Compare ordinary checkpoint readback directly against the ordered live index. The [paired publication trials](../benchmarks/results/2026-11-23-ordinary-checkpoint-readback/README.md) verified identical output and substantially lower allocation traffic on macOS APFS and Linux ext4. Full-history replay still reconstructs the index before staging.
- [x] Seek to verified checkpoint landmarks for range scans and reuse the block buffer. The [range regression and paired measurements](../benchmarks/results/2026-11-23-checkpoint-scan-seek/README.md) cover exclusive bounds, corruption before the seek point, and warm point-in-range and multi-block pages.
- [x] Reuse the most recently verified checkpoint block within point, range,
  and bulk reads. The [paired Linux syscall counts](../benchmarks/results/2026-11-23-checkpoint-block-reuse/README.md)
  cover single- and multi-block fixtures. Regression tests check that store
  and snapshot bulk reads detect block corruption on subsequent calls.
- [x] Add a bounded-memory historical checkpoint reader with per-block integrity checks and a shared store lock. It does not validate or replay the later log tail and is not a live writable index.
- [x] Add a read-only recovered checkpoint view that validates a bounded witnessed suffix and merges its key overlay with checkpoint point reads and scans. It rejects unacknowledged tails and holds a shared lock excluding cooperating writers; prefix hashing and total process memory remain unbounded.
- [x] Add sparse, verified-block checkpoint point-lookup landmarks without changing the block digest or on-disk format. [Paired measurements and model fuzzing](CHECKPOINT_LANDMARK_COMPARISON_2026_11_05.md) record modest median gains, mixed tails, 835,443 generated cases and additional in-memory metadata; total process memory remains unbounded.
- [x] Add an experimental writable checkpoint-backed store with a bounded suffix overlay, synchronized single-key and atomic batch writes, conditional updates and ordered scans. Capacity rejections precede append; V2 partial append/witness, V3 metadata fault and process-kill tests check fail-closed recovery. A short [model fuzz run](../benchmarks/results/2026-11-04-checkpoint-store-fuzz.json) checks repeated recovery and limit enforcement. It has no group commit; the opt-in automatic rollover added later is tracked below.
- [x] Stream an explicit new checkpoint from the verified on-disk base and bounded suffix, preserving historical key-count peaks and checking the output before publication. `rollover_to` switches the open store while retaining its exclusive lock and clears the overlay; the digest and checkpoint selection remain external. Rollover blocks reads and writes, and publication-sync errors have uncertain outcomes. A [model fuzz run](../benchmarks/results/2026-11-04-checkpoint-rollover-fuzz.json) checks the streamed checkpoint and historical peak against ordinary recovery.
- [x] Add an opt-in, synchronized managed checkpoint selection with fail-closed reopening and tests for corrupted selections, pre/post-rename failures, panics, writer exclusion, process termination and each directory-ancestor synchronization failure. The selection and directory are trusted metadata; ordinary `Store` and older revisions do not enforce it. A short [selection model fuzz run](../benchmarks/results/2026-11-04-managed-checkpoint-fuzz.json) exercised 8,327 inputs on revision `1bad912`. This does not schedule rollovers, reclaim logs, bound recovery time or establish physical power-loss safety.
- [x] Provide an explicit full-log rebuild of managed selection when its checkpoint is missing or its suffix exceeds limits. Verification, selection replacement, failed publication, process termination and lock exclusion are tested; this fallback loads a full index and is not bounded-memory recovery. Short model fuzz runs exercised [5,716 inputs](../benchmarks/results/2026-11-04-managed-rebuild-fuzz.json) on revision `2ee6d66` and [5,416 inputs](../benchmarks/results/2026-11-04-managed-ancestry-fuzz.json) on revision `3f4f1fb`.
- [x] Allow whole-log, historical live-key count and historical live-key byte caps during explicit managed-selection rebuild, rejecting over-limit recovery before publishing a new checkpoint. A short [reference-model fuzz run](../benchmarks/results/2026-11-04-rebuild-limits-fuzz.json) exercised 3,780 inputs on revision `1818168`. These per-call logical limits are not total-memory or persistent project quotas.
- [x] Validate and synchronize complete unacknowledged tails during checkpoint-store recovery without loading the full index, within the suffix limits. Partial single and batch records, invalid witness boundaries, V2 witness failures and V3 metadata failures are checked; sync failures have uncertain outcomes.
- [x] Admit writable checkpoint opens under an optional log scan byte ceiling.
  A pending tail reserves its second suffix scan before replay. Tests check
  exact limits, fail-closed corruption, and preserved selection and witness
  on rejected explicit and managed opens.
- [x] Add full-log backup to the checkpoint-backed store and stream record validation during backup, restore and format upgrade without materializing a full key index. Backup blocks mutations, checks all records, and restores into a separate store; opening that ordinary store still loads its index. The [V2/V3 bounded-recovery fuzz run](../benchmarks/results/2026-11-04-checkpoint-recovery-fuzz.json) exercised 18,619 inputs; a [backup-restore fuzz run](../benchmarks/results/2026-11-04-backup-restore-fuzz.json) exercised 21,685 inputs.
- [x] Add optional whole-log byte admission to historical and recovered read-only checkpoint views before checkpoint verification, with caller-selected checkpoint file/block and suffix limits. Tests cover exact boundaries, early rejection, combined caps, correct historical and recovered results, unchanged log contents and shared-lock exclusion. A [reference-model fuzz run](../benchmarks/results/2026-11-04-readonly-recovery-limit-fuzz.json) exercised 34,837 cases. Limits are per-open logical bounds, not total memory or elapsed-time guarantees.
- [x] Enforce recovered-view and writable checkpoint suffix-byte limits after verifying the checkpoint file and before reading its covered log. The [Linux ext4 traces](../benchmarks/results/2026-11-22-checkpoint-suffix-admission/README.md) confirm that over-limit opens skip the covered-data read. At the exact limit both APIs still detect prefix corruption and recover the expected suffix after the original bytes are restored.
- [x] Prepare checkpoint batch value locations during encoding and verify the
  expected log end before append. The encoding regression compares exact
  child offsets, lengths and checksums against the recovery decoder.
- [x] Clean recognized automatic-checkpoint stages before adopting a pending
  tail. Holding either staging parent busy rejects recovery with the witness
  and selection intact. Retrying after unlock adopts the verified tail.
- [x] Complete the live disk-backed index and bounded memory/cache management. Suffixes exceeding the selected caps need a newer checkpoint or ordinary recovery, and checkpoint openings hash the complete covered log prefix unless `open_managed_deferring_prefix_verification` defers it. Overlay limits are not total process-memory limits.
  The writable index's resident parts each have a limit and are reported.
  The block directory and landmarks are bounded by the checkpoint file and
  block limits, and the overlay by key-count and key-byte limits. An
  opt-in, least-recently-used [cache of verified blocks](../benchmarks/results/2026-11-26-checkpoint-block-cache/README.md)
  has an inclusive byte limit, follows rollover and online handoff, and
  leaves older checkpoints uncached. `checkpoint_memory_status` reports all
  three. In a 200,000-key synthetic run, an 8 MiB cache raised hot-set
  reads from about 95,000 to 1.65 million per second. A 1 MiB cache stayed
  within its limit. The figures are logical bytes, not a total
  process-memory bound.
  Read-only recovery and writable checkpoint opens now apply suffix overlay
  and operation limits before the covered-log hash. Rejected opens can avoid
  reading earlier history. The [paired Linux traces](../benchmarks/results/2026-11-24-checkpoint-suffix-preflight/README.md)
  check rejected and admitted opens with up to 32 MiB of covered history.
  Writable recovery also checks that replay and append refer to the same
  file. A complete unacknowledged tail uses one covered-log hash on the
  final writer descriptor and still verifies the exact replayed suffix.
  The [V3 adoption traces](../benchmarks/results/2026-11-24-checkpoint-tail-adoption/README.md)
  check both the read volume and synchronization of the updated witness.
  The checkpoint index shares one packed landmark array across its blocks.
  Directory and landmark capacities have fallible reservations bounded by
  the configured file and block ceilings. [Paired allocation measurements](../benchmarks/results/2026-11-24-packed-checkpoint-landmarks/README.md)
  cover three checkpoint fixtures and include lookups and scans.
  Checkpoint overlay versions share immutable key bytes. In the
  [allocation probe](../benchmarks/results/2026-11-24-checkpoint-overlay-keys/README.md),
  one put with a snapshot pinning 4,096 suffix keys requested 91.8% fewer
  allocator bytes. Overlay map nodes are still copied.
  Replay now reuses a standalone record's key buffer. The
  [recovery probe](../benchmarks/results/2026-11-24-replay-key-buffer/README.md)
  measures ordinary, writable checkpoint and read-only checkpoint opens
  with repeated and distinct keys. Batch staging and the recovered indexes
  still contribute to process memory.
  [Disjoint spill merge measurements](../benchmarks/results/2026-11-24-disjoint-spill-merge/README.md)
  show fewer bytes read during offline bounded rebuild when exact merge size
  can be calculated from run metadata. The temporary byte limit and input
  verification still apply.
  Bounded full-log and trusted-base rebuilds stream the final fan-in into
  the checkpoint writer. Exact-budget tests omit the final output run
  and sidecar and preserve the witness on one-under rejection. Corruption
  tests alter prefetched spill entries before emission and verify that
  the rebuild preserves the prior selection and pending witness.
  The final merge can include the newest in-memory chunk. In the two-record
  trusted-suffix fixture, this lowers the exact spill budget from 192 to
  100 bytes. If the chunk cannot join the fan-in, the ordinary spill path
  still admits an exact-budget merge of two small runs beside an older
  64-key run.
  The checkpoint writer and recovered view also accept a per-open suffix
  mutation ceiling. It counts repeated writes, tombstones, and each batch
  child. The writer applies the same ceiling before append and retains it
  through rollover and consuming compaction. The caller reapplies it on reopen.
- [x] Check and synchronize checkpoint selection and automatic configuration
  before pending-tail adoption on writable open. The V2 selection-sync and
  V2/V3 invalid-configuration regressions preserve the source witness, then
  verify that a successful retry adopts the complete tail.
- [x] Apply the suffix-byte cap before traversing checkpoint entries on recovered-view and checkpoint-writer opens. The [Linux ARM64 trace](../benchmarks/results/2026-11-23-checkpoint-suffix-admission/README.md) shows one buffered read for a rejected 65,536-key checkpoint and the same read volume as before at the exact accepted limit. Corruption and witness-preservation checks pass on macOS and Linux.
  At commit, check encoded size before allocating a checkpoint batch. In a
  Linux ext4 probe with a 4 MiB value, blind, conditional and transactional
  log-quota rejections and a condition mismatch each went from one allocation
  request of at least 1 MiB to zero. Accepted batches went from two requests
  to one. Reopens verified the expected state in every case. The probe
  measures allocations during submission and excludes caller buffers,
  transaction staging, and filesystem cache.
- [x] Reject a checkpoint payload that exceeds total block capacity before reading its index, while still checking exact entry packing for admitted files. Streaming writers check the minimum space required by the entry count before creating a stage. The [Linux ARM64 trace](../benchmarks/results/2026-11-23-checkpoint-block-admission/README.md) shows zero index reads on three rejected open paths.
- [x] Validate the offline bounded-spill rebuild from a trusted checkpoint
  and suffix. The [million-key pending-tail campaign](../benchmarks/results/2026-11-23-million-key-suffix-rebuild/README.md)
  exercises V2 on APFS and V3 on ext4, including exact output,
  ordered live-state verification and rejection before adoption on three
  independent limits. Linux ran rebuild and recovery under a 48 MiB
  address-space cap. The spill I/O, corruption and process interruption
  cases below cover separate failure conditions. Use a full-log rebuild
  when the base is unavailable or when validating historical key-byte peaks.
- [x] Add a historical live-key ceiling to bounded suffix rebuild. Tests
  reject both an excessive trusted base peak and a transient DB02 peak
  before tail adoption. Header admission rejects the excessive peak before
  hashing the covered log. The regression still detects a damaged prefix
  when the peak fits, and an exact-limit rebuild matches full replay.
- [x] Validate the spill-integrity fix for damage after a run is verified.
  Entry checksums bind the bytes used by lookup and emission. Tests cover
  132 single-byte changes after cursor open, a damaged merged entry behind
  an intact trailer, and the affected buffered reads. The
  [Linux EIO campaign](../benchmarks/results/2026-11-23-current-bounded-spill-eio/README.md)
  exercises returned I/O failures during spill work. These checks address
  accidental damage under the cooperating-directory contract.
  The buffered scan regression changes a value location across the first
  8 KiB payload boundary and a table slot after the first 8 KiB of offsets.
  It verifies intact entries up to the failure, checks that repeated reads
  reject the damaged entry without advancing, and compares every key and
  location after restoring the original run bytes and reopening the cursor.
  After the final cursor opens, also replace its bytes with a valid run
  from a different spill session. Both full-log and trusted-base rebuild
  tests reject that replacement, truncation, and entry damage, preserve
  the prior selection, and reproduce the exact checkpoint on retry.
  The expanded test passed on macOS and in both
  [hosted Linux Rust jobs](https://github.com/Eta06/EMDA-DB/actions/runs/45243354805).
- [x] Remove temporary key allocations from spill lookups, reuse sequential ordering buffers, and encode spill entries into bounded buffers. A [paired macOS replay](../benchmarks/results/2026-11-23-bounded-rebuild-allocations/README.md) recorded 83% fewer allocation calls. The tests cover maximum-width keys and existing spill corruption rejection. Allocation totals describe churn during a rebuild; peak memory remains a separate measurement.
- [x] Reuse a key buffer per active spill-merge input and exchange it with the last emitted key. The [paired follow-up](../benchmarks/results/2026-11-23-spill-merge-key-reuse/README.md) recorded a further reduction in allocation calls. Byte-identical checkpoint output and the existing corruption checks passed.
- [x] Kill full-log and trusted-base suffix rebuilds after an offset
  sidecar flush and after verified merge output, before deleting the
  input runs. The process tests require cleanup to report contention
  while the rebuild is alive. After the kill they check that the log,
  witness, trusted base, and previous selection are preserved, remove
  the abandoned spill stage explicitly, and compare the retry with a
  full-log reference checkpoint byte for byte. This exercises a running
  OS and complete unacknowledged tails.
- [x] Inject [spill offset and merge-digest damage](../benchmarks/results/2026-11-23-spill-intermediate-integrity/README.md)
  at those boundaries on macOS V2 and Linux V2/V3. Both bounded rebuild APIs
  reject the damage before tail adoption, preserve the existing selection,
  and produce a checkpoint matching ordinary full-log replay on retry.
  A separate [Linux ext4 spill I/O campaign](../benchmarks/results/2026-11-23-current-bounded-spill-eio/README.md)
  injects single `EIO` failures at 5,096 call sites across both rebuild paths,
  V2 and V3, and both witness positions. Each failure preserves the log,
  witness, and selection and cleans up staging. Every clean retry matches
  ordinary full-log replay byte for byte.
- [x] Run [real tmpfs byte and inode exhaustion](FOUNDATION_FAILURE_MATRIX.md#running-the-isolated-enospc-check) inside the bounded-rebuild spill stage. All eight full-log and trusted-base V2/V3 cases preserve the unwitnessed tail, witness, selection and trusted base. Managed reopen after retry matches ordinary replay.
- [x] Merge runs spanning the same number of chunks during bounded rebuild
  replay. Keep older runs closed until a merge needs them, and charge all
  runs, temporary output, and the sidecar to the existing byte cap.
  [Paired rebuild measurements](../benchmarks/results/2026-11-23-spill-merge-levels/README.md)
  cover small chunks and a fan-in of two.
- [x] Admit ordinary full-log recovery under a logical operation cap.
  Coverage includes zero and exact limits, a legacy fixture, V2 and V3
  witnesses, ordered batch children, and composition with log and live-key
  limits. A rejected input leaves a pending tail unadopted.
- [x] Rebuild a missing managed checkpoint directly from a complete witnessed log using `CheckpointStore::rebuild_managed_selection_full_bounded`. This path starts with an empty spill index and enforces whole-log, operation, spill, historical live-key count and historical live-key byte limits before adopting a tail. The witnessed log remains in place, and the checkpoint still records only the historical key-count peak. Tests compare exact checkpoint bytes with ordinary replay and cover missing selected files, intermediate batch peaks, changed tails, and a torn tail. Spill limits exclude checkpoint output, filesystem allocation overhead, and other process memory.
- [x] Recover a missing checkpoint for [1,052,672 live entries](../benchmarks/results/2026-11-23-million-key-bounded-rebuild/README.md) on macOS APFS and Linux ext4 with explicit replay and output limits. The Linux bounded rebuild and managed reopen ran under a 48 MiB process address-space cap. Both platforms verified all live entries and confirmed that rejected capacity limits preserved the previous selection.
- [x] Allow caller-selected checkpoint file and block-directory limits on full-log rebuild and its post-publication verification. The staged checkpoint must fit before a complete unwitnessed tail is adopted. Regression cases preserve the old witness and selection on output-limit rejection and on spill damage during emission, then verify exact-limit recovery.
- [x] Stream the published checkpoint recheck before managed selection without building a temporary lookup index. The [paired allocation measurement](../benchmarks/results/2026-11-23-managed-rebuild-publication-recheck/README.md) covers 131,072 keys and exact file and block limits. Regression tests cover late changes to the checkpoint, covered log, suffix and witness.
- [x] Apply independent checkpoint file and block limits to trusted-base suffix
  rebuilds. A replacement must pass staged verification before the witness
  advances. Tests on macOS and Linux ARM64 cover exact limits and preservation
  of the log, old witness and selection on rejection. Process-kill tests cover
  interruption immediately before and after witness advancement.
- [x] Reject occupied destinations before replay and recheck before advancing
  a pending tail during bounded full-log or trusted-base rebuild. Tests cover
  files, directories, dangling symlinks and a name created during replay.
  They check witness and selection preservation and byte-identical recovery
  on retry. Final publication still uses atomically enforced no-clobber semantics.
- [x] Apply the same witness protection to ordinary managed rebuilds. Check
  the destination and prior selection under the store lock before replay and
  again before pending-tail adoption. Tests cover an occupied name or malformed
  selection at either check and recovery after clearing the conflict.
- [x] Kill a full-log rebuild after staged checkpoint verification, after tail adoption, after checkpoint rename, before selection rename, and after selection rename. Tests check the visible witness and selection, preserve the source log, clean abandoned staging, and compare a fresh retry byte-for-byte with ordinary recovery. These tests cover process termination while the OS is running.
- [x] Reuse staged checkpoint verification for full-log tail adoption. [Linux ARM64 traces](../benchmarks/results/2026-11-22-full-rebuild-tail-reads/README.md) confirm one complete source read saved on unwitnessed-tail inputs. Injected pre-publication source-read faults check the old witness before adoption, the complete advanced witness afterward, and byte-identical recovery on retry.
- [x] Extend the [bounded rebuild model](../benchmarks/results/2026-11-22-full-rebuild-model/README.md) to full-log recovery with a missing selected checkpoint, variable-length keys, and complete unwitnessed tails. Exact admission and one-under checks cover source log bytes, operations, historical keys and key bytes, and output file and block limits. The Linux ARM64 sanitizer campaign ran 5,755 executions and macOS ran all 27 deterministic seeds.
- [x] Exercise spill-run and sidecar I/O faults before checkpoint publication with acknowledged and complete unacknowledged V2 and V3 suffixes. The [5,144-case Linux campaign](../benchmarks/results/2026-11-19-bounded-spill-io-faults/README.md) verifies rejection or complete publication, the prior selection on rejection, exact witness boundaries and a byte-identical checkpoint after clean retry. Exact offset-table reads now retry interruptions and bound writes even for an oversized sidecar. Both platforms passed the overflow regression and bounded rebuild controls.
- [x] Bind temporary spill runs to the in-process writer digest and private staging identity. The [substitution regression](../benchmarks/results/2026-11-19-rebuild-spill-identity/README.md) rejects a valid same-length run from another rebuild, including after the emission cursor opens. The clean retry reconstructs the original log values.
- [x] Read each spill entry within the exact span given by its adjacent offsets and check that its encoded length fills that span. The [paired Linux read traces and both platform suites](../benchmarks/results/2026-11-19-spill-entry-spans/README.md) cover rebuild beyond the recovered overlay limit and fail-closed handling of damage to either offset. This is a logical spill I/O measurement, with no elapsed-time or total recovery bound.
- [x] Buffer sequential spill payload and offset reads and batch offset-sidecar writes. Each decoded entry still checks its exact span and checksum. Merge and emission recheck the run digest before accepting the end of the buffered pass. The [paired full rebuild measurements](../benchmarks/results/2026-11-22-buffered-rebuild-spill/README.md) report latency, peak RSS, and matching checkpoint bytes.
- [x] Retain verified first and last keys per spill run and skip only out-of-range replay probes. The [cross-platform check and Linux measurements](../benchmarks/results/2026-11-19-spill-run-key-bounds/README.md) preserve per-entry and whole-run verification through merge and emission, including after a key is changed outside its original run bounds.
- [x] Bind bounded rebuild publication to the exact validated suffix and trusted log prefix. A [same-length tail replacement regression and read-fault campaign](../benchmarks/results/2026-11-19-checkpoint-replay-binding/README.md) cover rejection before adoption, protection during staging, and a clean retry. The validation also removes a redundant full prefix pass.
- [x] Recheck the base checkpoint after the pre-adoption boundary and reuse the independently bound log scan instead of hashing the covered prefix during two index-only checks. The [Linux ext4 measurements and source-read faults](../benchmarks/results/2026-11-22-bounded-rebuild-prefix-reads/README.md) show two fewer prefix reads, rejection before adoption after a changed checkpoint, and byte-identical output on every control and clean retry.
- [x] Bind ordinary checkpoint creation, live checkpoint copies and rollover, and streamed compaction checkpoints to the log bytes verified by replay. [Same-length replacement regressions and traced controls](../benchmarks/results/2026-11-19-live-checkpoint-binding/README.md) cover manual and automatic publication and confirm that the new digest also eliminates a separate full-log read.
- [x] Verify the trusted checkpoint prefix and replayed suffix against the writable log before checkpoint-backed open adopts an unacknowledged tail. A regression replaces a record after replay with a valid same-length record, checks that recovery rejects it without advancing the witness, and verifies normal recovery after restoring the original bytes.
- [x] Apply the same byte check to ordinary writable recovery, including ordinary checkpoint-based open. Recheck the validated log before witness advancement when a complete unwitnessed tail is present. Regression cases cover log growth, same-length replacement, and reopening after restoring the original log.
- [x] Recheck the bounded retained suffix before adopting a complete unwitnessed tail. The regression replaces either an acknowledged or an unwitnessed record with a valid record of equal length after replay, checks that the witness remains unchanged, and verifies recovery after restoring the replayed bytes.
- [x] Bind guarded online compaction to the initial history and catch-up bytes it validated. Linux ARM64 regressions reject a valid same-length replacement of an obsolete record in either range before publishing a sibling or starting reclamation, then verify a clean retry. The final callback pause includes one additional streaming read of the source log.
- [x] Exercise bounded rebuild above the recovered-overlay hard limit on macOS and Linux ARM64: a 16,389-distinct-key witnessed suffix with overwrites and tombstones is rejected by managed open, then rebuilt to the same checkpoint bytes and historical key-count peak as full-log replay. The log and witness remain unchanged. This is one clean workload, not a crash or power-loss campaign.
- [x] Compare bounded rebuild against full-log checkpoints on six deterministic mutation histories and five chunk/fan-in configurations, including ordered batch children, repeated writes, tombstones and tight operation/spill-budget rejections. The clean witnessed-suffix tests pass on macOS and Linux ARM64; they do not cover tail adoption, crashes or concurrent writers.
- [x] Run a 61-second instrumented Linux ARM64 differential fuzz campaign for bounded rebuild: 23,634 inputs without a reported finding. The [log and corpus](../benchmarks/results/2026-11-16-linux-arm64-bounded-rebuild-fuzz.tar.gz) are retained. Inputs were capped at 48 bytes and 12 suffix children; this does not exercise crashes, concurrent writers, or physical power loss.
- [x] Continue that bounded-rebuild campaign for 301 seconds from its generated corpus: 121,721 additional inputs without a reported finding. The [long-run log and corpus](../benchmarks/results/2026-11-16-linux-arm64-bounded-rebuild-fuzz-long.tar.gz) are retained; the same input and fault-model limits apply.
- [x] Add configurable per-open checkpoint file-size and block-directory-entry caps, preserving them through explicit, managed and automatic rollover and blocking compact-and-replace handoff. Tests cover exact boundaries, zero-block empty views, rejected candidates, snapshot continuity, unacknowledged-tail rejection before adoption, selection preservation and full-log recovery. An earlier [model fuzz run](../benchmarks/results/2026-11-04-checkpoint-view-limits-fuzz.json) exercised 4,028 cases without a finding after an initial build failed for lack of temporary space. Explicit, managed and automatic rollover now enforce these caps while streaming a candidate, before publishing it; an independent `checkpoint_to` copy and compaction do not use the lower view caps. Four [further model campaigns](../benchmarks/results/2026-11-04-rollover-early-limit-fuzz.json) exercised 23,215 inputs without a finding. These logical caps are not persistent project quotas, do not bound total memory or disk use, and do not remove full-prefix hashing.
- [x] Add verified, non-overwriting compaction into a separate store while keeping the source intact and blocking concurrent mutations during the copy. Bounded groups of ordinary records synchronize before verification and publication; append, sync and pre-publication failure paths are tested.
- [x] Add separate-copy compaction for the checkpoint-backed store, streaming the verified source index and target validation and producing a checkpoint with a separately trusted digest. Tests cover corrupt staging data, process termination at staging and publication, and source mutation exclusion. A short [model fuzz run](../benchmarks/results/2026-11-04-checkpoint-compaction-fuzz.json) exercised 8,416 inputs; its binary hash was not retained. This is not a total-memory or power-loss guarantee.
- [x] Add a blocking Linux ordinary-store compact-and-replace handoff with a verified sibling, atomic directory exchange, retained previous copy, preserved per-open limits, stale-lock identity checks, injected failures and process-kill coverage. It requires a trusted same-parent directory and cooperating current-version clients; it does not perform online reclamation or establish physical power-loss behavior.
- [x] Add a blocking Linux checkpoint-store compact-and-replace handoff that streams a verified compacted checkpoint, preserves managed/automatic settings and per-open limits, retains the old log, and tests document indexes, injected errors and process termination. Old managed selections may need full-log recovery after their paths move; this is not online compaction or physical power-loss proof.
- [x] Profile and reduce managed checkpoint handoff pauses while preserving all file and directory synchronization. The managed state lock now covers the in-memory switch or failure update while the writer gate remains held through selection sync. [Paired APFS and ext4 trials](../benchmarks/results/2026-11-23-managed-selection-sync-readers/README.md) cover manual, on-demand, and worker rollovers, including sustained slot reuse and triggering-write pauses.
- [x] Remove duplicate entry hashes during streaming checkpoint creation and readback. [Paired publication runs](../benchmarks/results/2026-11-23-checkpoint-readback-digest/README.md) verified identical checkpoint bytes and reduced CPU time on macOS APFS and Linux ext4. Managed handoff pauses remain a separate measurement.
- [x] Avoid one duplicate parent sync after a managed selection or automatic configuration file replacement has already been synchronized. Replacement remains within the same staging parent; failure and process-interruption checks preserve the existing uncertain-outcome and marker-retention behavior. The [paired comparison and traced diagnostic](MANAGED_REPLACEMENT_COMPARISON_2026_11_06.md) recorded one fewer `fsync` for the traced fixture; noisy timings do not establish a general speedup. The broader handoff pause and resource work remain open.
- [x] Add opt-in persistent, on-demand automatic checkpoint rollover using two owned slots, with snapshot-safe slot reuse, corruption checks, configuration toggling, deadline preservation, fault injection and process-kill coverage. A short [model fuzz run](../benchmarks/results/2026-11-04-automatic-checkpoint-fuzz.json) exercised 3,423 inputs. This on-demand path does not itself schedule checkpoints in the background, reclaim live-log bytes, or impose total memory or storage quotas.
  The per-open `set_automatic_checkpoint_slot_protection(true)` option defers reuse while an inactive slot is pinned by a captured view. A foreground write requiring that slot is rejected before append with `WouldBlock`. The background worker skips the rollover and continues checking. This prevents new unlinked automatic checkpoints from accumulating behind those views while the option is enabled. Existing unlinked files, the live log, and operator-managed checkpoints are outside its scope.
- [x] Add a per-open logical log read ceiling for automatic checkpoint rollover. Admission charges three full-log passes and precedes slot cleanup, selection publication, and the triggering append. Tests cover exact admission, rejection with both slots preserved, and background-worker error reporting.
- [x] Add an opt-in, stoppable background worker for managed automatic checkpoints with threshold checks, explicit wake requests, single-worker admission, status/error reporting, snapshot/transaction coverage and safe shutdown. Workers are process-local, hold a store reference, stop on failure, and do not reclaim live-log bytes or establish a sleep/wake service.
- [x] Add an opt-in Linux ordinary-store guarded online-compaction prototype. It copies a verified snapshot, replays synchronized source boundaries while callbacks continue, pauses all callbacks for final replay and full verification, and atomically exchanges a verified sibling while retaining the old store. Tests exercise concurrent writes and snapshots, document index jobs, limits, corruption, injected failures and process termination. A repeated four-writer increment history checks every returned value and recovery through eight handoffs per test run. Twenty repeats used `/tmp` on tmpfs (160 handoffs, 20,480 increments); a full suite and five more repeats used the workspace overlay (48 handoffs, 6,144 increments). The overlay backing device was not independently verified, and neither setup models physical power loss. A [three-minute model run](../benchmarks/results/2026-11-04-online-document-fuzz.json) exercised 7,841 generated compaction cases without a finding. The [overlay recovery record](../benchmarks/results/2026-11-04-overlay-recovery-checks.json) also includes the 21-case compaction suite. The original `compact_and_replace` call is explicitly scheduled, does not support checkpoint stores or reclaim old copies, and offers no total-memory or pause-time bound.
- [x] Verify that partial source appends at each record offset on legacy, V2 and V3 logs, and injected V3 witness-read, witness-write, synchronization, timeout and panic failures during copy abort the handoff and do not publish a compacted store. Reopen either recovers the intact/complete source or fails closed without truncating it; an interrupted write can have an unknown outcome.
- [x] Add an opt-in ordinary `OnlineStore::compact_and_reclaim` handoff that removes the old log only after a verified, synchronized replacement. It retains the old lock and blocks replacement-store mutations until cleanup finishes, moves the old directory into a private marked stage before unlinking files, preserves residual stages on errors or unwinding, and distinguishes handoff from cleanup errors. Tests cover callback and path races, acknowledged concurrent writes, document data, resource limits, legacy/V2/V3, failure boundaries and process kills. Twenty tmpfs and five workspace-overlay repetitions checked 6,400 acknowledged increments across 100 reclaimed handoffs; the overlay backing device was not independently verified. A [local comparison](ONLINE_RECLAMATION_COMPARISON_2026_11_04.md) records cleanup time and named log lengths. Crash leftovers still require explicit inspection/cleanup, and physical power-loss validation remains deferred.
- [x] Add opt-in, stoppable ordinary-store reclamation scheduling with synchronized log-size and growth checks, explicit wake requests, one-worker admission and distinct handoff/cleanup failure reporting. Tests cover concurrent writes, path conflicts, shutdown, successful handoff followed by observation error, cleanup failure, panic reporting and recovery. A [clean-seed model fuzz run](../benchmarks/results/2026-11-04-reclamation-worker-fuzz.json) exercised 7,085 generated serial-client cases without a finding. Later, safely defer a check on the specific pre-compaction maintenance-lock conflict, retrying on the next scheduled/requested check and exposing a deferral count. Ambiguous I/O and cleanup failures still stop the worker. A [follow-up model campaign](../benchmarks/results/2026-11-04-reclamation-retry-fuzz.json) ran 6,716 generated serial cases without a finding. An [80-run contention campaign](../benchmarks/results/2026-11-04-reclamation-retry-stress.json) checked at least 175 deferrals, 105 handoffs and recovery on tmpfs and the workspace overlay. It does not delete crash leftovers automatically or bound storage, recovery or pause time.
- [x] Add opt-in cleanup of retired stages tied to the current witnessed log identity, either explicitly or before each reclamation-worker check. Verify the entire current log and snapshot before removal, skip locked or unexpected contents, use restartable ordered deletion, and stop on ambiguous I/O. Process-kill tests cover both initial reclamation and interrupted cleanup; cross-store and corrupted-current tests protect other copies. An [80-run stress campaign](../benchmarks/results/2026-11-04-scoped-retired-cleanup-stress.json) repeated selected tests on tmpfs and the workspace overlay, and [model fuzzing](../benchmarks/results/2026-11-04-scoped-retired-cleanup-fuzz.json) exercised 6,074 worker and 3,476 compaction inputs without a finding; the model campaigns did not induce interrupted retired stages. Named previous paths, older generic stages and other log identities remain for inspection. A malformed retired marker in the parent can defer compaction; the checksum is not authentication. This does not establish a total quota, bounded verification time or physical power-loss safety.
- [x] Add an opt-in whole-log admission cap to the bounded offline managed-checkpoint rebuild. It checks the file length under the store lock before checkpoint verification and tail adoption; admitted logs still undergo the existing full witnessed checks. This cap is per call and does not bound repeated verification I/O, elapsed time, process memory or total disk usage. It assumes cooperating writers and stable trusted source files.
- [x] Add opt-in automatic rotation and inactive-slot reclamation to authority-checked retained catalogs. The [cross-platform validation](../benchmarks/results/2026-11-19-authority-auto-reclaim/README.md) covers threshold and hard suffix admission, recovery after authority update failures, cancellation before the append, and process kills around rotation and a document commit at the original store path. Recovery still needs deployment-scale resource measurements and a complete policy for legacy archives and backups.
  Before encoding a retained mutation, check its exact frame size and ordered
  operation count. In a Linux ARM64 allocation probe with a 4 MiB value,
  both quota rejections went from three allocation requests of at least 1 MiB
  to zero, and the accepted batch went from three to one. Reopens verified the
  expected state after each outcome. These counts cover encoding and append
  requests on the calling thread and exclude the caller's input buffer,
  smaller requests, and filesystem caching.
- [x] Verify clean recovery and rotation at 1,048,576 keys on macOS APFS
  and Linux ARM64 tmpfs against ordinary replay and SQLite WAL/FULL.
  The [three-engine measurements](../benchmarks/results/2026-11-23-million-key-recovery/README.md)
  check every live key and value, and trace base reads during retained
  rotation. Follow-up [Linux ext4 and macOS APFS runs](../benchmarks/results/2026-11-23-million-key-authorized-restore/README.md)
  also verify local backup, archive retirement and restore under a fresh
  authority after four rotations. Both restores match all 1,048,204 final
  entries and verify the independently recorded preparation receipt.
- [x] Compare [two retained hashing changes](../benchmarks/results/2026-11-23-retained-hash-trials/README.md)
  at 524,288 keys on macOS and Linux ARM64. Both passed full-state
  comparisons. Neither reduced rotation CPU on Linux, so both changes
  were dropped.
- [x] Size retained rotations with an ordered walk over touched keys and base blocks. The [APFS and Linux ARM64 comparisons](../benchmarks/results/2026-11-23-retained-sorted-sizing/README.md) verify clustered and spread updates, preserve full corruption checks, and record lower median rotating-write CPU on the spread workload.
- [x] Retry interrupted one-byte EOF checks on file-backed authority
  records. The [Linux fault traces](../benchmarks/results/2026-11-23-retained-authority-eof/README.md)
  show eight formerly failed reopen reads recovering, while a returned
  I/O error still fails and the source files remain intact.
- [x] Complete live/online compaction, log garbage collection and bounded recovery. Explicit index checkpoints still hash the full covered prefix. Protect readers and snapshots during reclamation. Separate-copy compaction does not include later source writes; the guarded ordinary-store wrapper catches up later writes, can explicitly remove the old copy after handoff, and pauses callbacks for full final verification. Both blocking handoffs and the online wrapper require application coordination; the worker is explicitly started and stops on failure, and the ordinary-store compactor builds multiple in-memory indexes.
  Online compaction and scoped retired cleanup support a per-call logical
  source-log read ceiling. The [admission tests](../benchmarks/results/2026-11-24-online-maintenance-read-budget/README.md)
  exercise both replay phases with a captured snapshot, an exact budget,
  and refusal before either publication or retired-file removal.
  Explicit checkpoint copies and manual checkpoint rollovers also admit
  their logical source-log reads before replay. Exact-limit tests verify
  checkpoint reopen, prior-selection and snapshot preservation, and
  refusal before publication. An admitted copy still rejects an obsolete
  record changed after replay reads its original bytes.
  `OnlineCheckpointStore` now provides the checkpoint-backed online case.
  It compacts managed stores while callbacks continue and catches up
  acknowledged writes. It publishes a verified replacement with its own
  checkpoint and managed selection, and can then reclaim the previous
  generation. The [macOS APFS and hosted Linux evidence](../benchmarks/results/2026-11-24-online-checkpoint-reclaim/README.md)
  covers concurrent writes with an open snapshot, injected and process-kill
  interruptions at publication and retirement boundaries, and resumable
  cleanup. It also records released old-log space and writer latency at
  handoff. The final pause includes a full live-set comparison and a full
  source-log read, so it grows with the store. Recovery still verifies the
  full covered prefix. An opt-in `OnlineCheckpointStore` reclamation worker
  now schedules that handoff with explicit start and stop, one worker per
  handle, coalesced requests, and size and growth thresholds. Under the
  maintenance lease it defers while a replaced generation is still pinned,
  while disk-budget maintenance is outstanding, or when the budget cannot
  fit the replacement. It stops on a leftover previous path or an uncertain
  handoff. It does not bound reclamation latency or recovery, persist
  across reopen, or remove leftovers.
  Bounded reopen of the selected generation after a clean reclamation and
  after interrupted publication and retirement is exercised through
  `open_managed_with_total_recovery_scan_limit`. One byte below the
  checkpoint and log scan is refused with every file unchanged. The exact
  budget recovers every acknowledged value and keeps disk-budget charges.
  Scoped cleanup after an interrupted retirement now has the same ceiling.
  Recovery still scans the complete covered log, so the bound grows with
  the store. `open_managed_deferring_prefix_verification` now removes that
  dependence: without a tail to adopt, recovery reads the checkpoint and the
  suffix only, and a bounded `verify_covered_prefix` restores the full check
  later. The [regressions](../src/checkpoint_store/tests/deferred_prefix.rs)
  show a deferred open admitted at exactly the checkpoint plus suffix bytes
  and refused one byte short, where a full open needs the whole log. They
  also cover a bounded verification refused one byte short, damage to an
  obsolete covered record that a full open rejects and verification finds
  before failing the store closed, a damaged live value failing its read,
  and a pending tail adopted with the full hash. Removing the deferral or
  the verification fails a test. This trades open-time detection of damage
  that no read touches for bounded recovery, as the storage contract
  describes. Checkpoint creation and compaction still read the whole log.
- [x] Implement opt-in authority-backed retained cutover with a witnessed base and suffix, original-path older-reader rejection for the tested binaries and authority-checked selection. The [format specification](STREAMING_RETAINED_BASE_SPEC.md) defines the supported protocol and trust assumptions. The [buffered cutover campaign](../benchmarks/results/2026-11-19-buffered-retained-export/README.md) verified the complete base and exercised kernel failures before the original-path fence on Linux V2 and V3.
- [x] Screen successor block and anchor limits against the rebased totals
  before creating the base file. Rotation checks the actual layout as it
  streams entries and keeps full successor readback before selection.
  Tests cover impossible limits, a first key that exceeds the anchor
  allowance despite feasible totals, and exact limits on reopen.
- [x] Check the full block layout and live-key budgets during export sizing
  for retained import and cutover. Rejections leave the private stage
  without a base file. The exact-budget test reopens the verified import
  and checks the original log and witness bytes.
- [x] Allow explicit retirement of the ordinary cutover archive after verifying the authority-selected state, matching independently retained archive fingerprints, and synchronizing a verified backup of the selected generation. The [retirement regression](../benchmarks/results/2026-11-19-cutover-archive-retirement/README.md) checks stale and damaged backups, archive substitution, and retry after the first unlink.
- [x] Measure local verified backup, legacy archive retirement and restore after repeated automatic rotation on macOS APFS and Linux ext4. The [lifecycle runs](../benchmarks/results/2026-11-23-retained-archive-lifecycle/README.md) compare every live entry in the restored and authority-selected stores with the workload model and record sampled staging allocation.
- [x] Restore an independently bound backup directly into a fresh authorized
  catalog. Tests cover prior-authority rejection, damaged staged data,
  uncertain parent sync, a lost registration response, and document index
  and raw-key recovery through the new authority. This exercises a local
  restore. Independent off-host restore remains deferred.
- [x] Record the prepared restore independently before publishing its
  directory. Process-kill tests exercise both sides of the rename, with
  absent destination rejection, exact reconciled registration and
  preserved source authority and log. These tests exercise a running OS.
- [x] Inject [102 returned Linux filesystem errors](../benchmarks/results/2026-11-23-retained-archive-eio/README.md) during archive retirement, covering each observed sync and unlink ordinal with V2 and V3 source fixtures. Verify the selected store and an independently bound local restore before each clean retirement retry.
- [x] Reject a locked inactive generation or one with unowned contents before advancing the retained authority revision. Verify that a rejected attempt leaves the authority and inactive files intact, and that a clean retry still fences older revisions before retiring the slot.
- [x] Discard a verified abandoned cutover preparation before or after cutover. The [cleanup regression](../benchmarks/results/2026-11-19-abandoned-cutover-cleanup/README.md) checks the live source after a process kill, refuses registered or selected catalogs, and preserves unknown entries.
- [x] Preserve room to retire the inactive retained generation under a
  persisted catalog quota. Tests exercise exact rotation and append
  limits, verify that rejections preserve the authority, log and witness,
  and reopen and reclaim the old slot before appending.
- [x] Bound logical copy and verification reads for retained backup and
  restore, and bound verification and any suffix confirmation during
  prepared authority registration. The [retained format specification](STREAMING_RETAINED_BASE_SPEC.md)
  describes the ceilings. Regressions verify that short budgets preserve
  the destination, retained receipt callback, local witness and authority
  as applicable, and that admitted corrupted bytes still fail verification.
- [x] Bound uncertain cutover recovery and verification before legacy
  archive retirement. [Cutover tests](../src/retained_candidate/writable/managed/authority/cutover/tests.rs)
  cover exact admission, corruption under an admitted budget, and retries
  after a partial unlink and after both archive names are absent.
- [x] Complete the retained-history lifecycle for independently retained backups and measure recovery at deployment scale. Retained reopen verifies the entire admitted base and replays a bounded suffix. Rotation is synchronous. Limits do not bound all allocations or the total disk space across active and retired files. Any path that skips full verification needs a documented corruption model and equivalent validation. Reclamation must preserve captured reads and transactions, recover from interrupted publication, and reject stale generations according to the authority contract.
  The [million-key larger-suffix comparison](../benchmarks/results/2026-11-24-million-key-wide-suffix/README.md)
  exercises 32,768 mutations per epoch and local authorized restore on macOS
  and Linux. A Linux reopen trace attributes most read bytes to the base.
  The retained retirement path reports final catalog-sync failures. The
  regression checks that the marker survives a failed payload-removal sync,
  then reopens and verifies the selected state and cleanup retry after either
  final sync boundary.
  Rotation no longer has to be synchronous. `begin_rotation`,
  `RetainedRotationJob::prepare` and `complete_rotation` prepare the
  successor on another thread while writes continue, then catch up the
  writes made since the capture. Managed and authorized catalogs keep their
  selection and authority publication. A catalog quota reserves the
  successor during preparation and admits catch-up exactly. The
  [regressions](../src/retained_candidate/writable/managed/tests.rs) cover
  concurrent writes during preparation, with reopen and reclamation. They
  also cover an authorized rotation that advances the authority, a dropped
  job, a child process that exits mid-job, refusal after another rotation
  or without preparation, and the quota refused one byte short. Removing
  the catch-up or the reservation fails a test. In a
  [200,000-key run](../benchmarks/results/2026-11-26-retained-rotation-job/README.md)
  writers were excluded for about 10 to 37 ms instead of about 100 ms for
  `compact`. Recovery at deployment scale still needs a defined deployment.
  A process-kill regression interrupts retirement on both sides of its
  rename and then interrupts a subsequent document commit before its witness
  advances. Bounded startup checks both interrupted operations together.
  A one-byte-short budget or a corrupt selected base preserves the catalog
  and authority record. The exact budget recovers the entire document
  transaction, resumes retirement and permits another durable write.
  The R1 checks found that a worker could not see suffix occupancy, so it
  learned that the suffix was full only from a refused write.
  `suffix_usage` now reports committed bytes, operations, replay work and
  overlay keys against the persisted limits, on retained stores and
  managed and authorized catalogs. A [regression](../src/retained_candidate/writable/managed/tests.rs)
  fills the overlay until a new key is refused. It checks the counts
  across reopen and their reset by a prepared rotation and by `compact`;
  zeroing a field fails it. In the [R1 measurements](../benchmarks/results/2026-11-26-reference-deployment-r1/README.md),
  30 occupancy-driven rotations ran on the reference deployment while
  writes continued. Kills during preparation, at completion and at
  reclamation all recovered every acknowledged batch, with cleanup
  removing the stage or restart reclaiming the old slot. Recovery
  at that scale took 103 to 167 ms. `reclaim_inactive` still excludes
  writers, for 54 to 850 ms per rotation in these runs.
- [x] Check the current readers against an `EMDALOG4` unknown-header fixture with a valid later record and `commit.state`, plus ordinary-store open without the sidecar, on macOS and Linux ARM64. They reject the fixture without changing the log; this does not implement the proposed format or prove a complete upgrade and downgrade protocol.
- [x] Model selected future reclamation hazards: reused offset/length/CRC identities, split epoch and location publication, snapshot pins, and pin-counter overflow. The sequential model demonstrates counterexamples and checks candidate rules; it does not exercise the engine, concurrent memory ordering, crashes, ranges, or recovery.
- [x] Test that checkpoint rollover retains existing log bytes and snapshot values, and that an observed value rewritten at another location conflicts with an in-flight read-set transaction. The V2 tests exercise manual and automatic rollover and reopening; they do not implement reclamation, bound recovery or establish power-loss behavior.
- [x] Exercise a snapshot and read-set transaction across both automatic checkpoint slots being reused, including an overlay tombstone, paginated reads, conflicting writes and managed reopen. This single controlled interleaving is not crash or power-loss evidence and does not exhaust concurrent schedules.
- [x] Add explicit cleanup for new versioned staging markers and payloads from backup, restore, upgrade, checkpoint and compaction in a trusted parent directory. A shared/exclusive advisory directory lock coordinates cooperating new operations; cleanup skips unrecognized markers and symlink payloads and synchronizes the directory. Process-kill tests cover staging and publication boundaries, but do not establish power-loss behavior.
- [x] Decide the symlink-alias policy: the engine synchronizes resolved destination ancestry, while creation and durability of caller-owned aliases remain the caller's responsibility. It cannot discover other aliases, and some managed operations retain only resolved paths. Synchronize each alias's containing directory and its ancestors before depending on that alias, or use canonical paths. The existing directory test confirms that alias parents are not synchronized; physical power-loss behavior remains untested.
- [x] Define a conservative [legacy staging lifecycle](LEGACY_STAGING_LIFECYCLE.md): retain unknown unmarked paths by default and require coordinated, evidence-based operator review before any manual quarantine or removal. Tests check preservation of all five old prefixes, a directory and a symlink. These names cannot authorize automatic deletion; new marked cleanup remains opt-in, depends on filesystem lock/sync behavior and trusted cooperative directory access, and is not secure erasure or an automatic service.
- [x] Add initial bytewise ordered scans with exclusive bounds and pagination. Each page is limited to 1,024 entries and 32 MiB of key/value data; ordinary scan pages can see changes. Continue until an empty page; a byte-limited page can be short.
- [x] Add single-key compare-exchange for conditional put/delete, synchronized on success and serialized against mutations; it does not detect ABA changes or provide multi-key transactions.
- [x] Add signed 64-bit atomic increment with checked overflow and specified byte encoding; it is serialized against mutations.
- [x] Add bounded multi-key reads from one captured index state, preserving input order and missing keys. This is not a multi-key transaction.
- [x] Provide the same bounded multi-key read semantics on the checkpoint-backed store, with concurrent batch-visibility and response-limit tests.
- [x] Implement bounded atomic multi-key write batches as single synchronized DB02 records, including failure, crash-state, format-compatibility and recovery checks. DB02 records are unreadable by earlier revisions; batch writes require witnessed stores.
- [x] Profile and reduce compare-exchange/increment/batch contention without weakening their semantics; they currently exclude all concurrent writers, including writers to other keys.
  Compare-exchange and increment now downgrade the exclusive barrier to
  shared access once their record is queued, so ordinary writers join their
  group commit. Every exclusive writer, including another atomic of the
  same key, still waits for the acknowledgement. A blind batch without
  live-key limits takes shared access like a put. The
  [contention run](../benchmarks/results/2026-11-26-atomic-write-contention/README.md)
  measured median put p50 falling from 18.1 to 12.9 ms and wall time from
  3.78 to 2.65 s on APFS. Its regressions hold a sync open and check
  queueing, same-key ordering, visibility and reopen, with two mutation
  checks. Atomics of different keys still serialize, and `CheckpointStore`
  atomics are unchanged.
  Ordinary and checkpoint compare-exchange, checkpoint conditional batches,
  and integer increments verify stored values through fixed scratch
  buffers. The [macOS allocation comparison](../benchmarks/results/2026-11-24-streamed-conditions/README.md)
  measures 8-byte, 65,537-byte and 4 MiB mismatches. Tests check rejection
  after late-block corruption and compare checkpoint base and suffix values.
  Checkpoint conditional writes now take shared state access during value
  verification while holding the writer gate. A paused-read regression
  checks point reads and snapshot consistency before the commit, writer
  exclusion, mismatch and successful reopen.
  Writing checkpoint read-set transactions also validate under shared
  state access while retaining the writer gate. The regression detects
  a range phantom before exclusive admission and confirms cancellation
  releases the gate and staged reservation without appending a record.
  Ordinary blind and transactional batches admit log and group-commit
  capacity before allocating one encoded record. The
  [allocation probe](../benchmarks/results/2026-11-24-single-buffer-ordinary-batch/README.md)
  measures admitted and rejected 4 MiB batches. A regression verifies
  byte-for-byte DB02 compatibility and reservation cleanup at submission.
- [x] Implement a bounded optimistic serializable read-modify-write transaction prototype, including point/range reads, read-your-writes, rollback on callback error, conservative store-wide conflict detection and atomic DB02 commit. Independent operations and group commit are not transactions.
- [x] Add bounded point-conditional atomic batches to the checkpoint-backed store, including concurrent transfer, validation, quota and uncertain-commit tests. A short [reference-model run](../benchmarks/results/2026-11-04-checkpoint-conditional-fuzz.json) exercised 10,251 inputs. This primitive compares current values, does not detect ABA or validate ranges, and is not a general transaction callback.
- [x] Add conservative optimistic transactions to the checkpoint-backed store without copying its full index. Each read and final commit checks a process-local generation; staged writes commit as one DB02 record. Tests cover conflicts, range scans, ABA, transfers, resource reservations, rollover, process termination after acknowledgement and uncertain commit failures. A short [reference-model run](../benchmarks/results/2026-11-04-checkpoint-transaction-fuzz.json) exercised 9,929 inputs. This mode conflicts on all intervening writes.
- [x] Add optional FIFO admission to checkpoint-backed transactions, with queue-order, nested-callback rejection, commit-failure and panic-wakeup tests. A short [reference-model run](../benchmarks/results/2026-11-04-checkpoint-fifo-fuzz.json) exercised 9,527 inputs. FIFO orders participating callbacks and commits, while other writes can still cause conflicts. Slow callbacks block queued participants and cross-thread dependency cycles are not detected.
- [x] Add operation-boundary deadlines for conservative and FIFO checkpoint-backed transactions, including queue expiry, expiry after a state-lock wait, successful synchronization finishing after expiry and uncertain I/O timeouts. A short [reference-model run](../benchmarks/results/2026-11-04-checkpoint-deadline-fuzz.json) exercised 9,002 inputs without deadline races. Callbacks and I/O are not forcibly interrupted.
- [x] Add bounded point read-set validation for checkpoint-backed transactions, with optional FIFO and deadlines. A [reference-model run](../benchmarks/results/2026-11-04-checkpoint-readset-fuzz.json) exercised 14,128 interleaving cases; a separate checkpoint-store model run exercised 8,655 cases. Logical point reservations share the staged-record budget; there is no total-memory bound.
- [x] Add bounded complete-range read-set validation for checkpoint-backed transactions. It captures every entry in requested bounds, detects phantoms and changes beyond returned pages, and permits unrelated writes outside the range. Tests cover item and key-byte limits and reservation cleanup; a short [interleaving model run](../benchmarks/results/2026-11-04-checkpoint-range-fuzz.json) exercised 11,394 inputs. Large ranges are expensive and may be rejected before returning a page.
- [x] Add an opt-in cumulative checkpoint read-set revalidation limit.
  Tests cover repeated generations, complete ranges behind one-entry pages,
  exact admission, caught exhaustion, phantom detection and reservation
  cleanup. The unit count excludes underlying block I/O and callback work.
- [x] Bound the aggregate encoded staged-record bytes held by concurrent transactions on one open store, with admission before staging and cleanup on completion or unwind. This is not a total-memory or cross-store quota.
- [x] Add opt-in bounded read-set validation that allows unrelated writes while preserving serializable point and range observations. The default transaction mode retains its store-wide conflict rule.
- [x] Add optional FIFO commit admission among callers that select it, with bounded queue and failure/panic wake-up tests, including delayed synchronization failure and panic while another transaction is queued. Other transaction modes and independent writes are outside the queue; there is no wait-time guarantee.
- [x] Add optional operation-boundary deadlines for all transaction modes, including timed FIFO queue removal and a distinct pre-commit expiry result. Tests verify expiry while waiting for the writer, successful synchronization finishing after expiry, and a synchronization timeout retaining an unknown outcome.
- [x] Avoid a full ordinary-store snapshot for standalone document point reads while retaining shared active-read admission, stored-value verification, conservative generation validation, conflict handling and uncertain-write rejection. Explicit transactions and checkpoint-backed reads still use their existing snapshot paths and limits.
- [x] Extend transaction model checking, fault campaigns, benchmarks and resource limits. Both validation modes retain a bounded full-index snapshot root, and writes may copy the index; callbacks are not automatically retried; read-set validation compares complete ranges while holding the writer barrier and does not provide absence-version tracking. A small [SQLite comparison](BENCHMARKS.md#two-key-transaction-comparison) found high prototype p99 under eight clients despite no disjoint read-set conflicts. Optional FIFO reduced that sampled tail at the cost of higher median latency and, for shared keys, many more retries; investigate admission and compare equivalent transactional workloads with PostgreSQL and other suitable engines.
  Writing ordinary-store transactions now take shared barrier access and
  validate under the group-commit queue mutex. Validation checks the
  published index and every queued, unpublished key, so independent
  transactions share syncs without weakening serializability. A
  transaction that conflicts with a pending write waits for it to publish.
  In the [paired measurement](../benchmarks/results/2026-11-26-pipelined-transaction-commit/README.md),
  8 disjoint read-set clients rose from about 165 to 680 transactions per
  second, with p99 from about 55 to 14 ms. Contended and conservative
  workloads kept their throughput and reported about four times as many
  conflicts. The [regressions](../src/store/pipelined_commit_tests.rs) hold
  a sync open and check disjoint queueing, point, range and conservative
  conflicts after publication, exclusive writers waiting, and invariants
  across reopen. Removing either mechanism fails a test. The
  [comparison with SQLite and PostgreSQL](../benchmarks/results/2026-11-26-transaction-engine-comparison/README.md)
  ran the equivalent serializable workload with full device flushes on
  every engine. With 8 disjoint clients, PostgreSQL reached 1,254 to 2,766
  transactions per second against 642 to 1,114 for ordinary read-set
  transactions. Checkpoint-backed transactions stayed near 180 to 260,
  with p50 of 30 to 46 ms, because that write path has no group commit;
  that work belongs to durable group commit in [roadmap step 6](ROADMAP.md#priority-5-performance-and-scalability).
  Under one shared pair, EMDA and PostgreSQL both retried heavily.
- [x] Share immutable ordinary-store index roots between snapshots and prepare a copy on write when necessary. Per-view and aggregate admission still count logical keys and key bytes for each snapshot. Index identity, generation and failure checks protect publication. The [contention comparison](SHARED_SNAPSHOT_COMPARISON_2026_11_04.md) records improved sampled writer throughput alongside mixed reader tails; writes can still copy the full index, and this is not a total-memory or persistent-index guarantee.
- [x] Release an ordinary transaction's private snapshot after validation while
  retaining the writer barrier, before committing. Other snapshots remain valid;
  the transaction's active admission remains held until it finishes. This can
  avoid a full index copy when no other reader retains that root. [Comparisons
  and recovery checks](TRANSACTION_SNAPSHOT_RELEASE_2026_11_14.md) record the
  observed behavior and limitations.
- [x] Add bounded, process-local read-only snapshots with stable paginated scans; each snapshot is released on drop and borrows the store.
- [x] Add checkpoint-backed read-only snapshots that retain a bounded block directory and suffix-overlay metadata, preserve captured reads across writes and rollover, and release their reservations on cancellation, drop, creation errors and panics. A short [reference-model run](../benchmarks/results/2026-11-04-checkpoint-snapshot-fuzz.json) exercised 10,633 inputs. Aggregate block, key and key-byte limits apply; expired idle views are reclaimed by later snapshot admission or explicit reaping.
- [x] Share the verified checkpoint descriptor and immutable directory across snapshots while retaining per-snapshot logical block charges. [Linux resource and exhaustion checks](../benchmarks/results/2026-11-22-checkpoint-snapshot-sharing/README.md) verify descriptor-free capture, lower allocation counts, and release after the last owner.
- [x] Share captured checkpoint overlays and detach a shared overlay before append. The [resource comparison](../benchmarks/results/2026-11-22-checkpoint-overlay-sharing/README.md) records lower snapshot allocations and a higher first-write cost, while snapshots retain their logical reservations and earlier batch state.
- [x] Reclaim expired idle checkpoint snapshots on later admission or explicit reaping without interrupting in-progress reads. A short [checkpoint-store model run](../benchmarks/results/2026-11-04-checkpoint-reaper-fuzz.json) exercised 10,906 inputs; it does not exercise expiry races, which have targeted tests.
- [x] Add per-store aggregate limits for active snapshots, logical snapshot key count and logical snapshot key bytes; release reservations on drop. Both writable backends now expose their aggregate logical budget and permit lower limits, rejecting reductions below live reservations; ordinary transaction snapshots, standalone document point reads and online compaction use the same budget.
- [x] Add explicit read-only snapshot cancellation and optional operation-boundary deadlines; cancellation releases the retained index view and reservation and expired reads fail.
- [x] Reclaim expired, idle snapshot views on later snapshot admission or an explicit reaping call, without interrupting in-progress reads. Busy views are skipped.
- [x] Add an explicitly started, stoppable snapshot reaper for each writable store. It skips busy views, exposes status, stops on errors or panics, and releases its worker lease on exit. Tests cover both backends, deadlines, concurrent starts, busy reads, failure, panic, in-flight shutdown and restart. A [local concurrency stress run](../benchmarks/results/2026-11-04-snapshot-reaper-stress.json) repeated the busy-view, cancellation, drop and admission tests 20 times. Without the worker, later admission, explicit reaping, cancellation or drop still reclaim eligible views.
- [x] Make aggregate snapshot reservations configurable and observable for both writable stores, including supported compaction handoffs. Ordinary transactions, document point reads and online compaction share the ordinary snapshot admission budget; checkpoint transactions do not use checkpoint snapshot slots. [Local stress, model fuzzing and contention measurements](SNAPSHOT_BUDGET_CONTROLS_2026_11_05.md) record scope and observed variability. Limits reset on reopen and do not cover total memory or all project resources.
- [x] Add cooperative cancellation with an optional deadline for key-value and document transactions on both writable stores. FIFO admission checks cancellation while waiting and removes cancelled waiters; callbacks, other internal lock waits and I/O remain non-interruptible. Tests cover atomic document/index/raw rollback, queued followers, cancellation around locks and automatic rollover, and successful or failed synchronization after cancellation. [Local stress](../benchmarks/results/2026-11-04-controlled-transaction-stress.json) repeated fault, queue and six-client recovery tests 20 times; [model fuzzing](../benchmarks/results/2026-11-04-controlled-transaction-fuzz.json) exercised 11,160 controlled cases and 30,185 regression cases. A [paired overhead comparison](TRANSACTION_CANCELLATION_COMPARISON_2026_11_04.md) showed mixed results and noisy tails. Engine-confirmed cancellation is distinct from an unknown I/O outcome.
- [x] Make pre-commit writer-barrier admission and transaction state-lock admission responsive to cancellation and deadlines. The lock queues timed waiters, wakes them on release, preserves fail-closed writer-panic behavior, and rechecks controls before submission. Targeted tests cover held locks, poisoned stores, FIFO followers, reservations and recovery; see [measurements and limitations](INTERRUPTIBLE_TRANSACTION_LOCKS_2026_11_05.md). Callback work, other internal locks and I/O are not interrupted; scheduling and completion remain unbounded.
- [x] Run combined [document budget, controlled-transaction and checkpoint read-set models](../benchmarks/results/2026-11-05-combined-admission-filter-fuzz.json) after merging the lock and filter changes; three finite campaigns exercised 22,336 inputs. The merged stable/Rust 1.85 hosted CI and targeted local checks passed. Broader concurrency and crash models remain open.
- [x] Add safe live-log reclamation compatible with all snapshot lifetimes. The optional snapshot worker does not bound reclamation latency and stops on error. Snapshot counters are not total process-memory or cross-store quotas.
  Owned online snapshots retain their captured values through Linux
  handoff and reclamation. One aggregate budget accounts for live and
  retired generations. Drop or cancellation releases the captured
  generation; retired disk blocks can remain pinned while a view is open.
  A synchronized handoff releases the retired store's last live index root
  while each snapshot continues to own its separately captured root.
  Closing an online handle also releases its uncaptured live root. Enabled
  direct and snapshot read admission counts in-flight reads across handoff.
  Deadline-based owned snapshots can release an unlinked generation on a
  later capture, explicit idle reaping or an optional worker that follows
  the online handle. All three skip busy views.
  A per-handle logical byte limit can defer manual and scheduled handoffs
  before publication when owned snapshots would retain too much retired
  history. The limit counts a generation once, follows subsequent handoffs,
  and releases its charge when the last view releases the generation.
  Active log growth, named copies without snapshots, temporary files, and
  filesystem allocation are outside this limit. Long-lived views can still
  postpone compaction.
  The [paired macOS read comparison](../benchmarks/results/2026-11-24-online-read-admission/README.md)
  records the counter's steady-state throughput and its variability.
  Checkpoint-backed online stores follow the same rule: owned
  `OnlineCheckpointSnapshot` views keep their generation's descriptors, so
  reclamation unlinks the old names at handoff and the disk space returns
  when the last view is dropped. The measured release matched the retired
  log length on APFS and Linux. `OnlineCheckpointStore` now has the same
  per-handle `set_retired_snapshot_log_limit`. A handoff is refused before
  it reads, reserves or writes anything when the current generation is
  already pinned, and under the final barrier, before the exchange, when a
  view first pins it during the copy. The
  [regressions](../src/checkpoint_store/online/tests/retired_limit.rs) cover
  exact and one-short limits with a held snapshot, history accumulating
  across two handoffs and released by each generation's last view, a view
  taken during the copy, reopen and cleanup after that refusal, and
  concurrent readers and writers during a pinned handoff. Removing either
  admission point makes a test fail. Borrowed snapshots and transaction
  views live inside callbacks, which handoffs exclude. Long-lived owned views
  still postpone compaction, the limit counts logical log bytes only (a disk
  budget charges the whole pinned tree), and reclamation latency stays
  unbounded.
- [x] Add per-open ordinary-store group-commit byte/record reservation limits and status, including live reconfiguration, rejection before submission and preservation across supported handoffs. [Fault, stress and performance evidence](GROUP_COMMIT_LIMITS_2026_11_05.md) records limitations and mixed measurements. These logical caps do not bound caller threads, other locks, checkpoint-store writes, process memory or project resources.
- [x] Add per-open direct-write admission on both writable backends, including lock waiters, atomic reconfiguration, failure/unwind release and compaction-handoff preservation. [Measurements and limitations](DIRECT_WRITE_ADMISSION_2026_11_05.md) document workload variability; transactions use separate limits and this is not a project quota.
- [x] Add an opt-in per-open active-call limit for independent key-value `get`, `get_many` and `scan` on both writable stores, enabled before sharing, including waiters, atomic reconfiguration and handoff preservation. An [earlier always-on prototype](../benchmarks/results/2026-11-05-direct-read-fuzz.json) was exercised by three finite model runs with 45,094 generated inputs without a finding. The [opt-in version](DIRECT_READ_ADMISSION_2026_11_05.md) has separate stress, model and paired performance evidence, including observed regressions. Transactions, snapshots, document APIs, maintenance, other stores and total resources remain outside this counter.
- [x] Add configurable request and connection limits, overload isolation and deadlines with explicit unknown outcomes.
  Both writable stores have bounded admission and cooperative deadlines.
  The [self-hosted service](SELF_HOSTED_SERVER.md) limits connections and
  project requests. The [Harbor ingress](../deploy/harbor/README.md#authenticated-ingress)
  rejects excess authenticated requests for a saturated project before routing.
  The [SDK regression](../sdk/python/test_emda_db.py) verifies that a neighboring
  project remains available and that a forwarded write with a lost response
  returns an unknown outcome. Pre-authentication connections share a listener budget.
- [x] Bound admitted transactions on each open writable store, including FIFO waiters and callbacks, with a configurable lower limit, overload rejection, status reporting and compaction-handoff preservation. [Model fuzzing](../benchmarks/results/2026-11-04-active-admission-fuzz.json) exercised 61,252 cases and [50 repeated checks](../benchmarks/results/2026-11-04-active-admission-stress.json) covered concurrency, cancellation, panic and online handoff; separate poisoned-lock tests include reopen and recovery on both backends. A [comparison](TRANSACTION_ADMISSION_COMPARISON_2026_11_04.md) records variable overhead and an unmerged atomic-counter experiment. Limits reset on reopen and do not cover direct writes, independent snapshots, other stores, caller threads, total memory or fairness.
- [x] Run the full local stable, Rust 1.85 and release matrix on the merged admission and document-input changes. Four [merged-model campaigns](../benchmarks/results/2026-11-04-admission-input-merged-fuzz.json) exercised 44,576 cases without a finding. These finite serial campaigns do not replace wider fault, concurrency or deployment testing.
- [x] Add an optional per-open log-file length cap with concurrency-safe admission, rejection before replay and unknown-outcome handling.
- [x] Apply an optional whole-log byte cap to the checkpoint-backed store before replay, unacknowledged-tail adoption and serialized writes. Checkpoint rollover does not reclaim the old log; the cap is not a persistent or project-wide quota.
- [x] Reserve log space for in-flight records before group commit, allowing independent log-capped writes to share synchronization without exceeding the cap. Rejected preparation releases its reservation; uncertain commit failures poison the store and recovery recounts the log. A short [8,498-input model fuzz run](../benchmarks/results/2026-11-04-log-limit-fuzz.json) checks record lengths, rejected writes and reopening.
- [x] Add an optional per-open live-key count limit, allowing existing-key updates and freeing slots after deletions, with serialized admission for membership changes. Enforce it during recovery for every historical prefix; a historical peak can require compaction into a separate copy before opening under a lower cap.
- [x] Add an optional per-open live-key byte limit with serialized membership changes, constant-time counter updates, ordered batch admission and recovery checks at every historical state. Fault tests reopen after uncertain writes, and a short [12,102-input model fuzz run](../benchmarks/results/2026-11-04-key-byte-limit-fuzz.json) checks repeated reopening and rejected writes. This logical limit excludes index overhead, values, snapshots and total memory, and is unavailable with checkpoint recovery because checkpoints lack the historical byte peak.
- [x] Allow updates to already-present keys under the count/byte caps to share synchronization. A shared write barrier prevents concurrent membership changes; grouped sync failure and panic tests fail closed and preserve quota accounting. A configured log cap reserves space for each in-flight record.
- [x] Add a configurable per-open aggregate transaction reservation limit and usage counters for both writable paths. Changes are serialized with reservations, reject reductions below currently held bytes, and survive supported compaction handoffs; reopening resets the limit. Checkpoint read-set observations share this budget. A [26,466-input serial model campaign](../benchmarks/results/2026-11-04-transaction-budget-fuzz.json) and [120 repeated local tests](../benchmarks/results/2026-11-04-transaction-budget-stress.json), including eight-client contention and online-copy reconfiguration, found no issue. Direct writes, snapshots, allocator overhead, total memory and persistent project quotas remain outside its scope.
- [x] Bound logical bytes and directory entries across a retained catalog's writable operations with an opt-in per-open limit. The [storage admission regression](../benchmarks/results/2026-11-19-retained-catalog-storage/README.md) covers tail-adoption rejection, authority updates, exact rotation headroom, and accounting for archives and abandoned stages.
- [x] Check retained base framing and provable limits before copying a detached candidate into a writable generation. The [Linux import traces](../benchmarks/results/2026-11-23-retained-import-preflight/README.md) show that block-limit rejection skips the full base transfer on both create paths.
- [x] Defer the retained base copy until the private suffix has passed
  bounded replay. Tests cover corrupt suffix bytes and operation, work
  and overlay rejections without creating the destination base file. A
  [paired Linux trace](../benchmarks/results/2026-11-23-retained-suffix-first/README.md)
  confirms this ordering through the public authorized restore API.
- [x] Bound catalog quota walks to one directory iterator. A 64-level
  catalog failed to reopen under a 32-descriptor process limit on macOS
  and Linux before the fix. It now admits an exact-quota write, rejects
  over-quota writes and opens, and recovers the acknowledged value.
- [x] Persist logical file-byte and entry ceilings in the selected managed or authority-backed retained generation. Reopen enforces the selected policy before tail adoption, and rotation prepares its successor within both the existing and requested ceilings.
- [x] Admit initial retained catalog publication under a persistent quota for candidate imports, backup restores, witnessed copies, independent-authority preparations and original-path cutover. The original-path budget includes the peak during fencing and the legacy archive hard links.
- [x] Stream writable retained suffix recovery and rebase history through the 64 KiB recovery reader. The shared batch decoder retains keys and value locations until validation and admits the batch count before allocating child metadata. The suffix byte budget still governs bytes checked for the outer checksum and acknowledged digest.
- [x] Add independent touched-key limits to file-backed detached replay and
  restore. Repeated deletes of absent keys consume one entry per distinct
  key, even when the live-set usage stays flat. Limit failures precede
  restore staging and preserve detached suffix digest checking.
- [x] Check detached restore's exact output log length, live-key count
  and key bytes after authenticated replay and before sorting or staging.
  Regressions cover exact limits, one-under limits and an undersized log
  header. The staged writer still verifies and reserves the output.
- [x] Reject occupied detached-restore destinations before replay or
  staging, and use an empty suffix's base frame for early output-limit
  rejection. Tests cover a corrupt body, exact limits, pre-existing names,
  and a destination created at the rename boundary.
- [x] Allocate recovery scratch on demand up to the admitted input length. A positional test reads and authenticates a 13-byte suffix without reserving a full buffer or reading outside that suffix. In 800 warm-cache opens per variant on macOS ARM64, ordinary median open time was 68 vs 66 µs for a 772-byte log and 461 vs 460.5 µs for a 380,956-byte log. The small-log p95 was 91 vs 94 µs. This comparison measures latency on one host, with no process-memory or latency bound established.
- [x] Skip per-value index hashing for single puts rejected by the retained suffix operation cap. The [replay regression](../benchmarks/results/2026-11-19-retained-suffix-admission/README.md) checks full record and witness integrity, precedence, and preservation of the committed prefix.
- [x] Check the bound base length and authority-approved suffix endpoints before retained replay. The [admission tests](../benchmarks/results/2026-11-19-retained-recovery-preflight/README.md) verify early rejection and show that a valid record of the proposed length still needs the exact proposed digest.
- [x] Check the fixed retained base header and digest trailer before replay. The regression rejects a malformed frame or self-consistent substitute of equal length before parsing an incomplete suffix. A corrupt body with the expected trailer still fails full verification, preserves the witness, and permits recovery after the original base is restored.
- [x] Use the verified anchor to skip oversized single-entry retained blocks on definite point misses. The [ext4 positional-read traces](../benchmarks/results/2026-11-22-retained-oversized-block-miss/README.md) cover a gap after a 16 MiB value and a full-value hit. The regression preserves digest rejection for reads and scans of the damaged block.
- [x] Fill a retained scan page with earlier suffix rows before reading the next base block. A regression checks that a one-row page can finish before a damaged oversized block and that pages requiring that block still reject its bad digest. Existing tests check shared base/suffix entry and byte budgets.
- [x] Compute the exact retained successor size from authenticated entry lengths during the rebase history scan. Sizing verifies the canonical base header, trailer, candidate blocks for suffix-touched keys and the witnessed suffix. The staged merge authenticates every base block. The [successor open](../benchmarks/results/2026-11-19-single-pass-retained-successor/README.md) verifies the synced output while building its sparse index. A complete source recheck precedes publication.
- [x] Hash buffered retained-base values directly from the admitted input slices during eager verification. The indexed block reader also uses its authenticated input buffer for value visitors. Validation covers interrupted reads, truncated values, touched-block corruption and exact EOF budgets.
- [x] Restore an ordinary store from retained inputs using authenticated value locations. Replay applies the existing admission limits to every ordered batch child. Private output verification checks the restored keys and value digests. The [paired restore measurement](../benchmarks/results/2026-11-19-retained-restore-locations/README.md) records the memory reduction, increased restore time and platform coverage.
- [x] Read grouped restore values into their final record buffers. The
  [paired memory measurement](../benchmarks/results/2026-11-23-grouped-restore-buffer/README.md)
  found lower peak process RSS on macOS and Linux for 3.75 MiB values,
  with every output independently reopened and verified.
- [x] Stream source-bound retained suffix export into private staging. Compare historical and live source state using authenticated value digests. The [paired export measurement](../benchmarks/results/2026-11-22-streamed-suffix-export/README.md) records a reduction in peak RSS with a higher export latency on a large-value workload.
- [x] Enable runtime SHA-256 acceleration on ARM64 macOS and Linux. The [paired recovery measurement](../benchmarks/results/2026-11-19-arm64-sha-restore/README.md) records the measured restore and eager-open gains, independent digest verification, cross-backend restore compatibility and forced-software tests.
- [x] Enforce persistent project-wide memory and storage quotas, including independent authority storage, backups, recovery and background work.
  The [hosted deployment](SELF_HOSTED_SERVER.md#maintenance-on-the-project-volume)
  bounds the live volume and stages recovery plus backup work on the same
  filesystem. The worker and maintenance cgroups bound memory even when
  run together. The [off-host receiver](SELF_HOSTED_SERVER.md#receive-an-off-host-archive)
  verifies the separate quota mount and the archive digest before publishing.
  The [fleet authority](../deploy/harbor/README.md#private-fleet-controller)
  verifies its own volume and bounds state to one live and one staged
  record. These are provisioned ceilings on each resource, including
  separate allocations on other hosts. Automated quota provisioning and
  cross-host capacity planning are operations work.
  A first single-store slice adds a persistent logical disk budget for
  managed checkpoint stores. Appends and online compaction are admitted
  against live files, a durable replacement reservation, a previous
  generation awaiting removal and generations still held by owned
  snapshots. The [macOS APFS and hosted Linux evidence](../benchmarks/results/2026-11-25-checkpoint-disk-budget/README.md)
  records charged against observed bytes from writes through compaction,
  retirement and snapshot release, plus refusals and interrupted
  maintenance. That embedded-only budget is logical; the service evidence
  above covers filesystem allocation and process memory.
  Embedded scope at the Steps 1–3 milestone: managed checkpoint stores have
  a persistent disk budget, and retained catalogs a persisted
  catalog-wide quota. [R1](../benchmarks/results/2026-11-26-reference-deployment-r1/README.md)
  measured one catalog's footprint against its quota and its worker RSS.
  A project-wide quota needs a project, so its acceptance is the same
  [roadmap step 5](ROADMAP.md#priority-4-secure-service-and-project-isolation)
  criterion, which also names memory, storage and background work.
- [x] Measure process-isolated authority-backed reopen and rotation against a paired ordinary control at 131,072 keys on macOS APFS and Linux ext4. The [recovery measurement](../benchmarks/results/2026-11-19-authorized-recovery-resources/README.md) checks every key and records reopen latency, peak process RSS and sampled transient allocation.
- [x] Demonstrate the priority's exit criteria: independent concurrent clients, transactional atomicity, acknowledged-write recovery under the documented fault model, and measured memory within configured limits. The [exit demonstration](../benchmarks/results/2026-11-26-durable-storage-exit-demonstration/README.md) runs four concurrent clients of serializable transfers, with automatic rollovers and a disk budget. It kills each of 12 rounds with `SIGKILL` and verifies an unchanged total and every acknowledged write after each reopen: 1,198 on macOS and 1,198 on hosted Linux, the latter under a 64 MiB address-space limit with a 3.72 MB peak. These are process kills; physical power loss and a networked service are out of scope.

No optimization may weaken the durability, isolation or recovery guarantees in force. Preserve failures and unresolved gaps in reports rather than marking them complete without evidence.

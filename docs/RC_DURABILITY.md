# 1.0 RC Durability Evidence (`acceptance:durability`)

This record consolidates durability verification executed against a development checkout for [the 1.0 release plan](RELEASE_PLAN.md#09x--compatibility-and-fault-qualification) (`acceptance:durability`) and [release risk register](RELEASE_RISKS.md). Release gates remain unchanged.

## Provenance and environment

- **Commit:** `3ce170a6fedc7175b7422274409a0d692b94a78f` (dirty checkout; new [tests/rc_durability.rs](../tests/rc_durability.rs) and this report added alongside pre-existing workspace changes)
- **Host:** `Darwin arm64` (macOS)
- **Toolchains:** `rustc 1.100.0 (0ef1bc386 2026-11-09)`, `Python 3.15.2`
- **Cargo settings:** `CARGO_TARGET_DIR=/tmp/emda-06.agFQ36/check-08deps` (`check-08deps-fuzz` for fuzz replay), `CARGO_INCREMENTAL=0`, `CARGO_PROFILE_DEV_DEBUG=0`, `CARGO_PROFILE_TEST_DEBUG=0`
- **Release `emda-server` SHA-256 (used by `test_tls_restart`):** `c6a084b6a7de78116f764b69eeb341c4e0d2c99a490998a08066b3ddfdad5697`

## Scope of the follow-up

[One-hour package endurance](../benchmarks/results/2026-12-13-package-recovery/endurance/)
at `2ba662ff` verified 24,576 slots per profile before and after clean
restart. There were 16 economy busy replies across the run and no OOM
events. Repeat on the frozen build including the later KV response change.

[Timed mutation runs](../benchmarks/results/2026-12-13-recovery-fuzz/) on
`7b3232ca` completed all 50 declared targets. [Two-host package recovery](../benchmarks/results/2026-12-13-package-recovery/)
on `2ba662ff` checked six interrupted workers and restored both profiles
between macOS and Linux in both directions. These development runs
do not qualify the final binary.

[Full one-shot EINTR campaign](../benchmarks/results/2026-12-13-eintr/)
on `7b3232ca` passed all nine Linux syscall groups across 5,206 injections.
Repeat on the frozen source alongside the separate EIO campaigns.

[Linux results and commands](../benchmarks/results/2026-12-13-rc-faults/)
record 38 passing tests and two separate kernel ENOSPC probes on the
development engine at `78cf1a17`. The two revised integration tests
also passed on macOS. Repeat against the frozen release source.

After the initial run, the mixed writer was bounded to exactly one
unacknowledged round after each wave. Otherwise a delayed observer could
see unexpected future rows. The parent checks consecutive receipts and
the terminating signal. A process failure from another cause cannot pass
as a kill. Each model has its own commit boundary within the last round.
The interruption need not fall inside a write. The artifact corruption
test explicitly creates a V2 store on both platforms so it can mutate
the sidecar witness. Linux V3 metadata has separate coverage.

## Added RC durability test

Added [tests/rc_durability.rs](../tests/rc_durability.rs) (cross-platform, non-ignored) to close two gaps in local always-run coverage:

1. **`economy_mixed_kv_document_sql_survives_sigkill_and_reclaim`**: Exercises `CheckpointStore::open_managed_with_deltas` with KV atomic batches, `DocumentDatabase::with_checkpoint_store` transactions and unique index queries, `SqlDatabase::with_isolated_checkpoint_store` multi-row statements, periodic `publish_delta` / `run_delta_maintenance`, and background `DeltaMaintenanceWorker` across three sequential `SIGKILL` waves (14 + 15 + 15 = 44 acknowledged rounds), `recover_delta_reclaim`, conditional `Store::discard_incomplete_tail` repair if an incomplete tail record is present, grant-zero `reclaim_delta`, and post-reclaim writes/reopen.
2. **`v2_and_economy_crash_and_corruption_matrix`**: Runs a cross-platform V2 atomic-batch prefix × torn `commit.state` witness matrix (7 log boundaries × 9 witness splits across `Store` and `CheckpointStore`, since [tests/commit_crash_matrix.rs](../tests/commit_crash_matrix.rs) is Linux-only) plus single-bit corruption (offset 0, middle, end) and 1-byte truncation across all persisted economy artifacts (`records.log`, `commit.state`, `checkpoint.selection`, `*.emda-cp`, `*.emda-run`), confirming fail-closed `InvalidData` / `Unsupported` errors without modifying damaged files.

## Verification summary

| Area | Suite / Target | Result | Notes |
| --- | --- | --- | --- |
| RC economy mixed-model crash & V2/economy matrix | `--test rc_durability` | **2 passed**, 0 failed | New cross-platform test |
| Directory sync order & symlink handling | `--lib directory::` | **2 passed**, 0 failed | Ancestor sync error propagation |
| Store fault injection (sync, ENOSPC, short read) | `--lib store::fault_tests` | **29 passed**, 0 failed | Includes `disk_full_at_every_record_offset_fails_closed_and_preserves_bytes` |
| Online compaction, handoff & reclaim faults | `--lib store::online::tests` (+ `checkpoint_store::online::tests`) | **114 passed**, 0 failed | Process kills, parent sync failures, retired cleanup |
| Staging ordering & marker cleanup | `--lib staging::` | **37 passed**, 0 failed | Marker retention, sync faults, retired kills |
| Economy delta blocks, quota, reclaim & worker | `--lib checkpoint_store::delta_` | **84 passed**, 0 failed | Includes `SIGKILL` at all 8 reclaim points and reserve rebuild |
| V2 witness, incomplete tail & checkpoint kill | `--test durable_witness`, `--test store_incomplete_tail`, `--test checkpoint_store_process` | **21 passed**, 0 failed | 16 + 4 + 1 |
| Delta damage, delta kill & v0.8 economy fixture | `--test checkpoint_delta`, `--test checkpoint_delta_kill`, `--test economy_v08_fixture` | **11 passed**, 0 failed, **1 ignored** | `paired_reopen_after_kills` diagnostic test ignored |
| Document & SQL `SIGKILL` recovery + retained seeds | `--test document_kill_races`, `--test sql_crash`, `--test retained_format_fixture` | **14 passed**, 0 failed | 4 + 8 + 2 |
| Plain & encrypted backup/restore | `--test backup`, `--test encrypted_backup`, `--test encrypted_v08_fixture` (`server,encrypted-backup`) | **27 passed**, 0 failed | 16 + 10 + 1 |
| Fuzz regression replay | `scripts/replay_fuzz_regressions.sh` | **6 targets / 83 seeds passed** | `bounded_rebuild` (28), `checkpoint_worker` (2), `managed_checkpoint` (7), `document_membership_union` (17), `document_range_planner` (6), `sql` (23) |
| Python observer, power-cut capture/evidence, ENOSPC, EIO/short-write/interrupt & fuzz workflow suites | `unittest` (22 modules under `scripts/tests/`) | **107 passed**, **2 skipped**, 0 failed | `test_tls_restart` and `test_real_upgrade` skipped in env-free batch |
| Live TLS ACK observer restart (`ordinary` + `economy`) | `scripts.tests.test_durability_observer.ObserverTest.test_tls_restart` | **1 passed**, 0 failed | `EMDA_SERVER` set to release binary above; 12 ACKs/profile + `SIGKILL` + pinned `journal_sha256` |
| Linux-only commit & file-limit suites | `--lib store::commit_process_tests`, `store::group_commit_process_tests` | **0 run on macOS** | Gated by `#![cfg(target_os = "linux")]` |

## Commands executed

```sh
TDIR="${CARGO_TARGET_DIR:-$PWD/target}"
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0

CARGO_TARGET_DIR="$TDIR" cargo test --locked --lib directory::
CARGO_TARGET_DIR="$TDIR" cargo test --locked --lib store::commit_process_tests
CARGO_TARGET_DIR="$TDIR" cargo test --locked --lib store::group_commit_process_tests
CARGO_TARGET_DIR="$TDIR" cargo test --locked --lib store::fault_tests
CARGO_TARGET_DIR="$TDIR" cargo test --locked --lib store::online::tests
CARGO_TARGET_DIR="$TDIR" cargo test --locked --lib checkpoint_store::delta_
CARGO_TARGET_DIR="$TDIR" cargo test --locked --lib staging::

CARGO_TARGET_DIR="$TDIR" cargo test --locked \
  --test rc_durability --test durable_witness --test store_incomplete_tail \
  --test checkpoint_store_process --test checkpoint_delta --test checkpoint_delta_kill \
  --test economy_v08_fixture --test document_kill_races --test sql_crash \
  --test backup --test retained_format_fixture

CARGO_TARGET_DIR="$TDIR" cargo test --locked --features server,encrypted-backup \
  --test encrypted_backup --test encrypted_v08_fixture

CARGO_TARGET_DIR="$TDIR-fuzz" \
  bash scripts/replay_fuzz_regressions.sh

python3.15 -B -m unittest -v \
  scripts.tests.test_durability_observer scripts.tests.test_power_cut_capture \
  scripts.tests.test_power_cut_evidence scripts.tests.test_crash_upgrade_drill \
  scripts.tests.test_enospc_container scripts.tests.test_fuzz_workflow \
  scripts.tests.test_sync_eio_campaign scripts.tests.test_double_eio_campaign \
  scripts.tests.test_concurrent_eio_campaign scripts.tests.test_sync_interrupt_campaign \
  scripts.tests.test_short_write_campaign scripts.tests.test_verify_one_shot_fs_results \
  scripts.tests.test_verify_double_eio_results scripts.tests.test_verify_concurrent_eio_results \
  scripts.tests.test_verify_handoff_eio_results scripts.tests.test_verify_configuration_eio_results \
  scripts.tests.test_verify_reclamation_eio_results scripts.tests.test_verify_staging_cleanup_eio_results \
  scripts.tests.test_verify_sync_interrupt_results scripts.tests.test_verify_short_write_results \
  scripts.tests.test_witness_retry_faults scripts.tests.test_compare_crashes

CARGO_TARGET_DIR="$TDIR" cargo build --locked --release --features server,packed-sql --bin emda-server
EMDA_SERVER="$TDIR/release/emda-server" \
  python3.15 -B -m unittest -v scripts.tests.test_durability_observer.ObserverTest.test_tls_restart
```

## Limitations of the initial macOS run

- **macOS V2 vs. Linux V3:** On `Darwin`, `Store::open` uses the V2 format (`records.log` + `commit.state`). Linux V3 (`user.db.commit.v3` xattr + anchor) tests ([commit_crash_matrix.rs](../tests/commit_crash_matrix.rs), [witness_anchor_recovery.rs](../tests/witness_anchor_recovery.rs), [metadata_witness.rs](../tests/metadata_witness.rs), [recovery_fuzz_seeds.rs](../tests/recovery_fuzz_seeds.rs), [concurrent_kill_history.rs](../tests/concurrent_kill_history.rs), `store::commit_process_tests`, `store::group_commit_process_tests`) did not execute on this host.
- **Process kills vs. power loss:** `SIGKILL` tests leave the OS kernel, page cache, and disk write caches intact and do not establish persistence across power loss or device write reordering.
- **Simulated disk exhaustion and sync faults:** Local runs used in-process `ENOSPC` / quota / sync closure injection; real kernel `ENOSPC` ([enospc_tmpfs.rs](../tests/enospc_tmpfs.rs), [checkpoint_delta_enospc.rs](../tests/checkpoint_delta_enospc.rs)), `EFBIG`/`SIGXFSZ` ([kernel_file_limit.rs](../tests/kernel_file_limit.rs), [kernel_file_limit_copy.rs](../tests/kernel_file_limit_copy.rs)), and `strace` syscall fault campaigns ([sync_eio_campaign.py](../scripts/sync_eio_campaign.py), [double_eio_campaign.py](../scripts/double_eio_campaign.py), etc.) require Linux/container isolation.
- **Fuzz replay only:** `scripts/replay_fuzz_regressions.sh` replays 83 static regression inputs without libFuzzer mutation or sanitizers.
- **Observer TLS scope:** `ObserverTest.test_tls_restart` kills `emda-server` after `record` completes rather than mid-flight; `CrashUpgradeTest.test_real_upgrade` was skipped because `EMDA_RELEASED_SERVER` was unset.

## Remaining blockers for `acceptance:durability`

1. **Controlled physical power-loss qualification on dedicated hardware (both `ordinary` and `economy`):** Run [scripts/power_cut_capture.py](../scripts/power_cut_capture.py), [scripts/durability_observer.py](../scripts/durability_observer.py), and [scripts/power_cut_evidence.py](../scripts/power_cut_evidence.py) on authorized disposable hardware with independent observer storage, recording device/firmware/filesystem/mount/write-cache policy, candidate binary SHA-256, and recovery outcome. The prior [Pi 5 physical cut](../benchmarks/results/2026-11-26-physical-power-cut) predates the candidate and covered `ordinary` only.
2. **Linux candidate execution of Linux-gated matrices and fault campaigns:** Run the Linux V3 crash/witness/process suites, disposable-container tmpfs `ENOSPC` (`enospc_tmpfs`, `checkpoint_delta_enospc`), `strace` `EIO` / double-`EIO` / short-write / sync-interrupt campaigns, and two-host [observer_process_drill.py](../scripts/observer_process_drill.py) against the exact Linux RC binary.
3. **Long mixed-load endurance and candidate fuzz campaigns:** Execute sustained mixed-load durability runs with independent ACK verification and timed `cargo +nightly fuzz` campaigns (with sanitizers) on the final RC commit.

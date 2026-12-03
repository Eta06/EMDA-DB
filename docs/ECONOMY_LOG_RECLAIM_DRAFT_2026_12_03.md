# Economy data log reclaim — design draft (2026-12-03)

Status: draft for decision. No code for disk format or ownership handoff is
written; the probes cited below are tests and an example in the economy
worktree.

## Problem

Economy data is a delta-mode `CheckpointStore` whose byte quota covers the
log and every store file. The log keeps every record. Deletes append
tombstones; fold replaces runs with a base but never shortens the log. A
long-lived project therefore reaches its quota regardless of live data, and
then stays read-only: test
`a_full_quota_refuses_tombstones_and_maintenance_until_it_is_raised` shows
tombstones refused once room is gone, fold refused until the limit is raised
by its whole reservation (+29.7 KB on a 272 KB store), and usage *growing*
after the fold (+1.4 KB). In the 300k-key TLS runs, ~71 MB of 268 MB is
used, almost all of it log. Reclaim is the product blocker for economy
projects, not group commit throughput.

## What can be reused

| Piece | Reusable as is? | Evidence / gap |
|---|---|---|
| Compacted copy (`compact_to` → `compact_checkpoint_with_hooks`): new log with only live records plus `COMPACTED_CHECKPOINT_FILE` | **Only without runs.** | Probe `a_compacted_copy_of_a_delta_store_keeps_only_live_records`: refused with runs (`full checkpoint verification does not support delta runs yet`); after `fold_deltas_into_base` the copy is exact (301 live keys) and the log drops 194,360 → 48,360 bytes. |
| Blocking handoff (`CheckpointStore::compact_and_replace`): candidate at a sibling path, managed selection, atomic directory exchange (Linux `RENAME_EXCHANGE`, APFS swap), previous generation kept | Mostly. | `source_directory_is_owned` rejects delta files (`*.emda-run`, selection v2, `.emda-stage-*`); it also rejects a disk budget. Consumes `self`, so the server must hold the project in a transition. |
| Online handoff (`OnlineCheckpointStore::compact_and_reclaim`): copy while writers continue, catch-up, short pause, exchange, unlink previous, snapshots of the old generation keep their descriptors | Pattern yes, type no. | Economy uses a plain `CheckpointStore` with a worker and group commit, not the online wrapper's generations. |
| Quota reservation (`reserve_delta_quota`) | Yes. | Must also cover the sibling directory and retired-but-pinned bytes (below). |
| Worker pause / gate | Yes. | `Capacity` already has a pause flag; the group commit leader drains through the writer gate. |

## Proposed shape (phase 1: blocking, per project)

1. **Trigger.** When `used ≥ limit − reclaim_reserve` (or on demand), the
   project enters a lifecycle transition: new requests wait up to their
   deadline or get a retryable "busy"; in-flight requests finish.
   The worker stops and joins; the group commit queue is empty, since every
   caller has finished.
2. **Fold** if runs exist, inside its own quota reservation (old base +
   runs). This step already exists.
3. **Compact** to a sibling `…/data.reclaim-<nonce>` (same parent, so the
   exchange stays one directory rename), with the reservation below.
4. **Prepare the candidate** for delta mode: managed selection v1 (no runs),
   the new log id and witness, the economy quota, empty run set.
5. **Exchange** the directories atomically, synchronize the parent, open the
   new generation with `open_managed_with_deltas`, set the quota and group
   commit, start the worker.
6. **Remove the previous generation** (now at the sibling path) after the
   exchange is durable. Then remeasure the quota.

Phase 2 replaces step 1's pause with the online pattern: copy while writers
continue, catch up the suffix, pause only for the final suffix, comparison
and exchange.

## Quota during the transition (old + new files)

- Peak = old generation (log + base + runs) + candidate (compacted log +
  checkpoint) + fold output if a fold runs first.
- **Upper bound reserved before starting:** candidate log ≤ sum of live
  record sizes ≤ old log bytes. Checkpoint ≤ old base + runs + overlay
  index bytes. The fold reserves as it does today. Admission uses the
  existing reservation, so a concurrent append (phase 2) cannot push the
  total over the limit.
- **Accounting must cover** the sibling directory (today `file_bytes` only
  walks the store directory) and, after removal, bytes still held by open
  descriptors of the previous generation (snapshots). Those count until the
  last such view is dropped, like `retired_runs`.
- **Trigger before it is too late:** reclaim needs headroom roughly equal to
  the live size. Start it when `limit − used < live_estimate + margin`,
  where `live_estimate` = base + runs + overlay bytes, measured not guessed.
  If headroom is already gone, report it as an operator action ("raise the
  limit by N bytes once"), never drop data or skip verification.

## Log identity and witness

- The candidate is a new log with a fresh `LogId` header and its own witness
  (xattr v3 or `commit.state` v2, whichever the platform uses). The copy
  verifies the source witness before publishing and the candidate's own
  witness at reopen, as `compact_and_replace` does today.
- Managed selection points at the candidate's `COMPACTED_CHECKPOINT_FILE`
  by its final absolute path and digest. Selection v2 is written only when
  runs exist, so a fresh generation uses v1, which old readers accept.
- Record format does not change. Group commit records stay ordinary
  records.

## Crash and reopen

| Crash point | State on disk | Reopen rule |
|---|---|---|
| Before or during compact | Source intact; partial sibling | Source opens unchanged. The sibling is an orphan, removed by reclaim cleanup (owned by a name and nonce, never a guess), and counted in the quota until removed. |
| After candidate is ready, before exchange | Source intact; complete sibling | Same as above: the candidate is never selected without an exchange. |
| After exchange, before parent sync | Either order may be durable | Each path is self-consistent (own log, witness, selection). Reopen opens whichever is at `data`; the other is the retired generation or the candidate. Classify the outcome as uncertain and reconcile on reopen; do not retry blindly. |
| After exchange, before removal | New at `data`, old at sibling | Remove the sibling on reopen (marker: the sibling's log id ≠ the active log id and the active selection does not name it). |
| During removal | Partial old directory | Finish removal; no read depends on it. |

The `publication_outcome` trackers used by the existing handoffs classify
certain versus uncertain failures. A failure from the exchange on fences
the handle.

## Snapshot protection

Snapshots and `get_many` captures of the old generation read through open
descriptors. Removal unlinks names only; their space is released when the
last view is dropped. These pinned bytes must be counted (see quota). The
blocking phase 1 has no live snapshots during the pause, because every
request has finished; phase 2 needs the online wrapper's generation
registry or an equivalent.

## Decisions needed

1. **Disk format and ownership handoff:**
   - Allow `compact_and_replace` on a delta-mode directory after a fold, or
     add a delta-specific variant that knows run files, selection v2 and
     stage directories.
   - Choose the marker format for the retired sibling.
2. **Server behavior during reclaim:**
   - Phase 1 pauses the project. A free-tier project of ≤ 256 MiB copies in
     seconds; measure before deciding.
   - Choose the client-visible error for the pause.
3. **Trigger policy:** automatic at a threshold or operator-driven first.
4. **Quota accounting extension** for the sibling and pinned bytes. This is
   needed in either phase.

## Measured: fold + compact_to on a 300k churn fixture (Atlas, 64 MiB)

Fixture: the TLS acceptance workload after 300k distinct keys were written,
then one churn pass (80% updated, 20% deleted) with group commit, 16
clients. Each phase ran in its own `--memory=64m --memory-swap=64m
--cpus=2` container (`examples/economy_reclaim_probe.rs`). The compacted
copy was a disposable sibling: no exchange, no new format. Log:
`benchmarks/results/2026-12-03-economy-reclaim-atlas-64m/fifo64-reclaim.log`
(sizes, times and memory reproduce the first run in `fifo-reclaim.log`,
whose key counts were invalid because the probe omitted the server's `K`
key prefix).

| Phase | Time | Disk (bytes) | Peak RSS (VmHWM) | cgroup peak / anon / file MiB | OOM |
|---|---|---|---|---|---|
| Source as served | — | log 53,760,028 + files 17,359,957 = **71,119,985** | — | — | — |
| Open delta store (4 runs) | 1.25–1.42 s | — | 6.0 MiB | 9.6 / 3.6 / 0.0 | 0 |
| Fold (4 runs → base of 242,036 keys) | 0.55–0.58 s | peak 78,139,150 (+7.0 MB new base); after **60,779,485** (log unchanged) | 6.2 MiB | 11.3 / 3.6 / 6.7 | 0 |
| compact_to sibling | 0.76–2.95 s | copy log 23,040,028 + checkpoint 6,960,136 = **30,000,164** (0.494 of source) | 10.2–10.5 MiB | 38.3 / 1.6 / 28.6 | 0 |
| Reopen copy by checkpoint + digest | 54–55 ms | — | 2.6 MiB | 7.7 / 0.3 / 0.0 | 0 |
| Verify every key of the copy | 0.16–0.45 s | — | 9.4–9.6 MiB | 7.8 / 7.1 / 0.0 | 0 |
| Verify source afterwards | 0.26–0.70 s | — | 10.6–11.9 MiB | ≤ 10.0 | 0 |

Every check matched exactly, on the source before and after and on the
copy: 240,000 live keys with their values, 60,000 deleted keys absent, and
a full scan returned exactly the 240,000 live keys.

- **Concurrent disk/quota need.** The fold peaks at 78.1 MB. The compact
  needs source + copy = **90.8 MB** at once. The in-process sampler saw only
  60.8 MB because `compact_to` stages the copy under another name before
  publishing it. 90.8 MB is therefore a lower bound from the final sizes,
  not a sampled peak. Old + new together are 1.28× the served usage. Once
  the old generation is removed, usage falls from 71.1 MB to 30.0 MB (−58%).
- **RAM.** Compaction streams: peak RSS ≈ 10 MiB. The 38 MiB cgroup peak
  is page cache (file 28.6 MiB, anon 1.6 MiB), which the kernel can
  reclaim under the limit. Reopening the copy for verification takes
  55 ms and 2.6 MiB RSS. Checking every key adds about 7 MiB of anon
  (block cache) and stays under 12 MiB. Phase 1 fits easily inside the
  64 MiB worker.

## Progress when the quota cannot hold the copy

Reclaim needs room for the new generation (about the live size: 30 MB
here) while the old one still exists. If `limit − used` is smaller than
that, there are three ways forward. None of them drops data or skips
verification:

1. **Reserve reclaim headroom up front (recommended).** Admission keeps
   `used + reclaim_reserve ≤ limit`, where `reclaim_reserve` is an upper
   bound for the new generation: base + runs + overlay index bytes plus
   live record bytes, tracked by the store and not guessed. Appends are
   refused earlier, so a full project can always reclaim within its own
   limit. Cost: the writable share of the quota shrinks by about the live
   size (30 of 268 MB here). Writes resume after reclaim.
2. **Operator grant.** Report the exact shortfall ("needs N more bytes
   once") and let the operator raise the limit temporarily, as the full
   quota test shows (+29.7 KB on the small fixture). This works today but
   is manual.
3. **Range-partitioned reclaim.** Copy and exchange one key range at a
   time, so the extra space is bounded by the largest range, not the
   whole live set. This needs a new disk format (the long-term leveled or
   partitioned base) and is out of scope for phase 1.

A tombstone-only cleanup or a fold never helps on its own: both add bytes
(see the full-quota test).

## Constraints kept

- **Torn tail:** a log whose last record is partly written (a
  crash mid-append) is refused at reopen with InvalidData or
  UnexpectedEof, exactly as on the ordinary single-record path; the group
  commit fault tests confirm it. Reclaim must not hide this: it starts
  only from a store that opened cleanly. Repairing a torn tail stays an
  explicit, separate operator action.
- **Correlations, not causes:** latency spikes during maintenance line up
  in time with merge steps and slow group fsyncs. That is a measured
  correlation, not a proven cause.
- **Allocator:** `MALLOC_ARENA_MAX=2` is approved only as an optional
  startup environment variable for an isolated Linux/glibc economy worker.
  There is no `mallopt` call, no default and no global setting in the
  shared server.

## First implementation (opt-in, operator-triggered, per project)

Decisions applied (2026-12-03):
- New projects target a reserved reclaim share. That is not built yet.
- First recovery of an existing tight-quota project uses an explicit,
  bounded, operator-given temporary grant. There is no silent limit
  increase.

Engine (`src/checkpoint_store/delta_reclaim.rs`):

- `CheckpointStore::reclaim_delta(self, sibling, grant)`:
  1. Remove orphans.
  2. Fold runs within `limit + grant`.
  3. Compute the **exact** compacted size: one put record per live key
     plus the log header, the checkpoint length from
     `checkpoint::file_bytes`, plus a 64 KiB metadata allowance.
  4. Refuse with `StorageFull` and the exact shortfall, before anything is
     staged, unless old generation + new bound ≤ limit + grant. The
     measured 90.8 MB is not used as the reserve.
  5. The copy is held to the computed log bound
     (`max_target_log_bytes`).
- It reuses `compact_and_replace` (copy, verified candidate, managed
  selection, atomic exchange, parent sync). A delta-aware ownership check
  admits only checkpoint-store files and managed bases; runs, stages and
  orphans must be gone. A missing atomic exchange is refused.
- **Selection binding:** before the exchange, the candidate's selection
  must name its final path (`<store>/COMPACTED_CHECKPOINT_FILE`).
- **Marker** `<store>.emda-reclaim`, written durably in two phases: begin
  (store, sibling, old log id) before staging, and ready (adding the
  candidate's new log id) before the exchange.
- The new generation is reopened (verified) and the parent synchronized
  before the old one is removed.
- `recover_delta_reclaim` runs before every open:

  | Condition | Action | Result |
  |---|---|---|
  | Store holds the old id | Remove the sibling (never one holding the old id or an unnamed log) | rolled back |
  | Store holds the new id | Verify by reopening, then remove the sibling | completed |
  | Anything else | Refuse; remove nothing | — |

Server (`emda-server`, economy projects only):

- Per-project approval through `economy_reclaim_max_grant_bytes`. A grant
  above it is refused.
- `reclaim_economy_data(grant, drain)`:
  1. Close admission: the project becomes `Transitioning`, so new requests
     get the existing retryable `Busy`.
  2. Drain leases until the deadline. If they do not drain, restore the
     project and exit before anything is staged.
  3. Stop and join the worker, take the sole store handle and reclaim.
  4. Reopen with quota, group commit and worker.
- After an uncertain failure the open path runs recovery. If recovery
  cannot prove the current generation, the project stays closed.
- The **operator trigger** (a protocol request or a local control) is not
  wired yet; it is a shared contract and needs a decision.

Tests:

- Engine:
  - The store shrinks and every key stays exact, also after reopen.
  - A tight quota is refused before staging, then succeeds with exactly
    the reported shortfall as grant.
  - An unprovable marker is refused and nothing is removed.
  - SIGKILL at eight points: before the marker → none; begin, candidate
    ready, ready → rolled back; exchanged, verified, removal started,
    removed → completed. Every case reopens to the exact data.
- Server:
  - A held lease past the drain deadline is restored with nothing staged.
  - The project answers `Busy` during the transition while another project
    keeps serving. After reclaim the keys are exact, the data is smaller,
    and the sibling and marker are gone; the same holds after a reopen.
  - An unprovable recovery keeps the project closed and removes nothing.
- A snapshot borrows the store, so none can be open while `reclaim_delta`
  consumes it; the server drains shared handles instead.

Known gaps:

- `compact_to` stages the copy under a random name in the parent before
  publishing it at the sibling path. A crash during the copy leaves that
  stage outside the marker's coverage. It is not removed (unproven), and it
  is not yet counted against the quota.
- The live-size pass reads every value once, which adds about one copy's
  worth of reads.
- The reserved-share admission for new projects is not built.

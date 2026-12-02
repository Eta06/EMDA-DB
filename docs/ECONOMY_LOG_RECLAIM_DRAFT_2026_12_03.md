# Economy data log reclaim — design draft (2026-12-03)

Status: draft for decision. No code for disk format or ownership handoff is
written; the probes cited below are tests in the economy worktree.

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

## Measurements to take before code

- Time and peak RSS of fold + compact for a 300k-key, 71 MB economy store
  inside 64 MiB (the compaction streams; confirm).
- Live-size estimate accuracy versus actual compacted log bytes.
- Headroom needed versus quota, so the trigger threshold can be set.

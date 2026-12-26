# Storage engine architecture

[Embed in Rust](../README.md#embed-in-rust) · [Compare stores](#ordinary-and-economy) ·
[Reads](#reads-and-memory) · [Writes](#writes-and-transactions) ·
[Recovery](#log-format) · [Backups and compaction](#backups-and-compaction)

When embedding EMDA-DB, use [`Store`](../src/store.rs) if the live key index
fits in memory.
[`CheckpointStore`](../src/checkpoint_store.rs) keeps the base index on disk
and limits the keys and bytes held for recent changes. Both append to
`records.log` and synchronize writes before reporting success.

## Boundaries

The [Rust API](../src/lib.rs) supports ordered key-value (KV) pairs.
Keys are nonempty byte strings. Values can be empty.
[`DocumentDatabase`](DOCUMENT_MODEL.md) adds indexed JSON collections.
[`SqlDatabase`](SQL_SUBSET.md) runs a SQL subset over that layer.
Keep raw writes out of reserved key spaces. The [Rust example](../tests/public_consumer.rs)
uses all three interfaces on both stores.

Transactions stay within one store. A writer holds an exclusive advisory
lock on the directory, so all processes must cooperate. The optional
[`emda-server`](SELF_HOSTED_SERVER.md) exposes selected operations over
its own TLS protocol with one active worker per project.

## Ordinary and economy

An ordinary project uses `Store`. For an economy project, the server
configures a managed `CheckpointStore` with a shared quota, group commit
and background index maintenance. A direct `CheckpointStore::open` in Rust
leaves these features off.

| Unsharded project | Ordinary | Economy |
| --- | --- | --- |
| Layout | `data/` for KV and documents, `sql/` for SQL. | One `data/` store with separate key spaces. Enable [documents and SQL](SELF_HOSTED_SERVER.md#economy-project-data) independently. |
| In memory | All live keys with value offsets, lengths and checksums. | Block directories, recent changes and a configurable cache of verified checkpoint blocks. |
| Point read | Find the offset, release the index lock and read the log. | Check recent changes, then delta runs on disk from newest to oldest, then the base checkpoint. |
| Writes | A bounded queue lets independent records share a sync. | By default, only independent `kv_put` and `kv_delete` requests can share a sync. |
| Capacity | Per-store log and live-key limits. | `economy_data_bytes` covers the shared log, indexes and maintenance space. |
| Reopen | Replay the log into the in-memory index. | Verify the checkpoint and its log prefix, check each run against its log range and replay the tail. |
| Offline backup | [Archive both stores together](SELF_HOSTED_SERVER.md#back-up-and-restore-an-entire-project). | [Archive the shared log](../deploy/harbor/README.md#restore-economy-data-from-an-encrypted-backup) and run `rebuild-economy-data` after restore. |
| Compaction | `compact_to` creates a separate copy of one plaintext store. | An administrator runs [`economy_reclaim`](../deploy/harbor/README.md#waiting-for-reclaim) for the whole project. |

[Native store encryption, packed SQL and fixed KV shards](COMPATIBILITY.md#pick-a-deployment)
require an ordinary project. Shards allow only KV get, put and delete for
data requests. Use an encrypted volume to protect economy data at rest.
Switching profiles in place is unsupported.

## Reads and memory

When the map of recent changes fills, the economy store writes a sorted
file called a **delta run**. The newest match wins. A deletion marker
hides older values. Scans merge these sources in key order.
Both stores verify the CRC of values read from
the log. A checkpoint can also supply a verified inline value without
reading its log copy.

`get_many` captures one view. Use a process-local snapshot for stable
paging across scans. Snapshots can retain older indexes and files.
Set the [block cache limit](../deploy/harbor/README.md#economy-block-cache)
to zero to disable caching of verified blocks. The limit excludes block
directories, active reads and filesystem cache. Neither store caps total
process memory.

A checkpoint indexes a log prefix and depends on the original log.
Protect the digest from `checkpoint_to` separately or safeguard the
managed selection file.
`Store::open_with_checkpoint` still loads the index into memory.
`CheckpointView` shows historical state. `RecoveredCheckpointView` also
replays a bounded, witnessed suffix. Both read-only views take a
shared lock that excludes cooperating writers.

## Writes and transactions

Both profiles append records and synchronize the log and commit witness
before publishing index changes and acknowledging writes. Overlapping
reads can still see the previous value.

- **Group commit** shares synchronization across independent records.
  A crash can leave only a prefix of an unacknowledged group on disk.
- **`write_batch`** publishes ordered puts and deletes together in one
  atomic record. It requires a witnessed log.
- **Rust KV transactions** see their own staged writes and commit them in
  one batch. By default, any intervening write causes a conflict. Read-set
  mode checks observed keys and complete scan ranges. The callback runs
  at most once. Callback errors discard staged writes but cannot undo
  external effects.

An append or sync error leaves the write outcome uncertain. Reopen the
failed store.
[Detailed mutation errors](STORAGE_TRANSACTION_CONTRACT.md#identifying-transaction-conflicts)
distinguish `Rejected` from `OutcomeUnknown`. Reconcile unknown outcomes,
including lost replies after submission, before retrying.

## Log format

`DB01` holds one checksummed put or delete. `DB02` wraps ordered `DB01`
records in one checksummed batch. The **commit witness** records the
committed byte boundary and log identity with a checksum.

- **V2** orders log writes before synchronizing `commit.state`. New standard
  stores use V2 on macOS and on Linux without extended attribute support.
- **V3** uses the Linux `user.db.commit.v3` extended attribute. One full
  inode sync covers data and boundary. `commit.state` anchors the log
  identity. Missing V3 metadata prevents reopening.

Writable recovery can verify, synchronize and adopt complete records
beyond the witness. Normal recovery rejects incomplete tails, checksum
failures and truncation below the witness without trimming the log.
[Legacy logs](VERSIONING.md#independent-compatibility-boundaries) lack a
witness. Rolling back a log and its witness together can evade detection.

## Backups and compaction

On plaintext stores, `backup` blocks writes while copying and verifying
the full log. This unencrypted copy includes obsolete and deleted values.
`Store::restore` verifies a staged copy. Both require a new destination.
A failed directory sync leaves publication uncertain. Stop the worker
for server archives and [test restores independently](OPERATIONS.md).

**Checkpoint rollover and delta merges leave the log intact.** The
economy worker can fold runs into a new base checkpoint. Compaction
copies live keys into a new log. Neither deletion nor compaction
guarantees secure erasure.

- **In Rust**, `compact_to` blocks writes while building a verified copy.
  [`OnlineStore`](../src/store/online.rs) and
  [`OnlineCheckpointStore`](../src/checkpoint_store/online.rs) allow
  callbacks during preparation, then pause them for final replay,
  verification and atomic exchange on supported Linux filesystems or
  macOS APFS. Replacement retains the old copy unless reclamation is requested.
- **Economy reclaim** drains active requests and needs room for both
  copies. The default reserve can cause early write refusals.
  Requests can receive `busy` during reclaim. The worker verifies the
  replacement before removing the old copy.

<a name="next-boundaries-to-design"></a>

## Limits and evidence

Checksums detect accidental damage but cannot authenticate a plain log.
Durability depends on the filesystem and device. The
[failure matrix](FOUNDATION_FAILURE_MATRIX.md) covers process crashes and
injected faults. Physical power loss requires [separate validation](DURABILITY_OBSERVER.md).

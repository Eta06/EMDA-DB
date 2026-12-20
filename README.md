<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/emda-db-dark.svg">
    <img src="assets/brand/emda-db.svg" width="342" alt="EMDA-DB">
  </picture>
</h1>

[![CI](https://github.com/Eta06/EMDA-DB/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Eta06/EMDA-DB/actions/workflows/ci.yml)
[![License: EMDA-DB 1.0](https://img.shields.io/badge/License-EMDA--DB%201.0-blue.svg)](LICENSE)
[![Version 0.9.0, experimental](https://img.shields.io/badge/version-0.9.0%20experimental-orange.svg)](https://github.com/Eta06/EMDA-DB/releases/tag/v0.9.0)
[![MSRV 1.85](https://img.shields.io/badge/rust-1.85%2B-informational.svg)](Cargo.toml)

EMDA-DB is a Rust database for **macOS and Linux**, available as an embedded
library or a standalone network service. Its transactional engine supports
ordered byte keys, indexed JSON documents, and a documented SQL subset.

**Experimental development branch.** The source version is `1.0.0-rc.1`.
[Candidate qualification](docs/RC_CHECKLIST.md) is still in progress. The [release list](https://github.com/Eta06/EMDA-DB/releases)
identifies published builds. Use matching client and server versions for economy
SQL, Lens editing and live Harbor controls. Build on macOS or Linux. See the
[Linux x86_64 package guide](docs/LINUX_RELEASE.md) for the binary archive
and signed provenance. The [upgrade drill](docs/UPGRADE_DRILL.md) covers
earlier releases, recovery of an economy project and repeated process loss.
Before upgrading a fixed KV shard, remove any unused `packed_sql` setting.
Review the [compatibility matrix](docs/COMPATIBILITY.md) and
[open release risks](docs/RELEASE_RISKS.md).
The Rust API and disk formats can change before 1.0. See the
[versioning and migration policy](docs/VERSIONING.md).

**Server profiles.** Normal projects serve KV, documents and SQL. Economy
projects use a disk-backed index and a shared data quota. They serve KV and
optionally [documents](deploy/harbor/README.md#economy-documents) and
[bounded SQL](deploy/harbor/README.md#economy-sql) in separate namespaces.
Economy projects reject native at-rest encryption. See the
[64 MiB TLS measurements](benchmarks/results/2026-12-12-economy-documents-64m)
for a mixed document and KV workload, including concurrent wake behavior.
See also [all three models under load](benchmarks/results/2026-12-12-economy-sql-64m),
[full scans before and after reclaim](benchmarks/results/2026-12-12-scan-locality)
and the [small KV comparison](benchmarks/results/2026-12-12-kv-mixed).
In that trial PostgreSQL led throughput at one and eight clients. The
transports and memory accounting differ across engines.

**[Lens for macOS](apps/lens/README.md)** saves connection profiles and
browses KV entries, edits JSON documents and runs parameterized SQL over
TLS. Writes require confirmation.
This branch requires conditional KV edits on the server. Lens in 0.7.0
uses unconditional writes. Read a key again after an
uncertain result. After checking the Swift and Python
requirements, use `./apps/lens/run.sh` or build a local, relocatable
`Lens.app` with `./apps/lens/package.sh`.

**[Harbor Web](apps/harbor/README.md)** opens locally with
`open apps/harbor/index.html` on macOS. Import local usage snapshots or drop two
exports from the same project to compare storage and memory. The browser
needs no server credentials. For live status, usage, wake and audited
reclaim, run the [local operator process](apps/harbor/README.md#live-operator-mode-07-onward)
with a project admin credential.

See the [release plan through 1.0.0-rc.1](docs/RELEASE_PLAN.md) for the
delivery order and acceptance criteria. The [operations guide](docs/OPERATIONS.md)
covers cutover, credential rotation and rollback.

## Quick start

Building the library or server requires Rust 1.85 or newer. Tests and
benchmarks use a bundled SQLite reference and require Rust 1.89 or newer.
To run a first test:

```sh
git clone https://github.com/Eta06/EMDA-DB.git
cd EMDA-DB
cargo test --locked --test atomic_batch
```

To embed it, clone EMDA-DB next to your application and add it to your
`Cargo.toml`:

```toml
[dependencies]
database-engine = { path = "../EMDA-DB" }
```

```rust
use database_engine::{DocumentDatabase, SqlDatabase, SqlOutcome, SqlValue, Store};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let store = Store::open("./example-data")?;
    store.put(b"greeting", b"hello")?;

    let db = SqlDatabase::new(DocumentDatabase::new(&store));
    db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL)", &[])?;
    db.execute("INSERT INTO users VALUES (?, ?)", &[SqlValue::Integer(1), SqlValue::Text("Ada".into())])?;
    if let SqlOutcome::Rows { rows, .. } = db.execute("SELECT name FROM users WHERE id = 1", &[])? {
        println!("{rows:?}");
    }
    Ok(())
}
```

## What works today

- **Key-value storage.** Point reads and writes, ordered scans, atomic
  batches, compare-and-exchange, and serializable optimistic transactions.
  Every acknowledged write is synced; the ordinary store can group
  independent transactions into one sync.
- **JSON documents.** Collections with schema validation; compound, unique
  and partial indexes; filters, projection, sorting, aggregates and indexed
  lookups. See the [document guide](docs/DOCUMENT_MODEL.md).
- **Embedded SQL**, through the Rust API. The [SQL subset](docs/SQL_SUBSET.md)
  lists every form and bound:
  - Tables with scalar and composite primary keys, `NOT NULL`, `UNIQUE`,
    `CHECK` and constant defaults. Table and column migrations preserve
    supported dependencies.
  - Online `CREATE [UNIQUE] INDEX` and bounded cost-based selection among
    competing single-table access paths.
  - `INNER`, `LEFT` and a first `RIGHT JOIN` of up to eight tables, using
    key, index or hash access, and a two-table `FULL JOIN`.
  - Aggregates, `GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT` and `OFFSET`, on
    one table or over joins.
  - Scalar and composite foreign keys with bounded `ON DELETE` and
    `ON UPDATE` referential actions, including `CASCADE` and `SET NULL`.
  - `[NOT] IN`, `[NOT] EXISTS` and scalar subqueries, including immediate
    outer-row correlation in supported single-table forms.
  - Derived tables, non-recursive CTEs, and bounded recursive CTEs for
    hierarchy and graph traversal.
  - Serializable multi-statement transactions of up to 1,024 staged keys
    and 16 MiB.
  - `EXPLAIN SELECT`.
  Every statement is bounded: exceeding a limit fails instead of
  truncating. On the ordinary `Store` a transaction snapshot holds at most
  16,384 keys, which limits SQL table size there; `CheckpointStore` does
  not have that limit.
- **Opt-in embedded SQL scans.** Build with `packed-sql` and call
  `SqlDatabase::enable_packed_scans` to reuse an authenticated, rebuildable
  projection for eligible numeric tables on an ordinary plaintext store.
  [Setup and limitations](docs/SQL_SUBSET.md#opt-in-packed-scans).
- **Recovery and maintenance.** Checksummed logs, commit witnesses, verified
  backup and restore, checkpoint-backed stores, and retained storage with
  quota-aware rotation. The [storage contract](docs/STORAGE_TRANSACTION_CONTRACT.md)
  defines acknowledgement, uncertain outcomes and filesystem requirements.
- **Self-hosted service.** [EMDA-DB Server](docs/SELF_HOSTED_SERVER.md) serves
  authenticated KV, document and SQL requests over hybrid TLS. Linux
  deployments support isolated project workers, request and disk limits,
  scoped credentials, and bounded backup maintenance. Administrators can
  [read disk usage and dedicated-worker CPU and RAM](docs/SELF_HOSTED_SERVER.md#reading-disk-usage)
  while the project's stores are asleep.
- **Harbor.** The experimental [managed service](deploy/harbor/README.md)
  gates project wake on authentication and routes to an isolated worker.
  A private-fleet drill recovered acknowledged data after fencing the old
  worker. Production high availability is in development.

## Being built now

- **SQL expansion.** More join, subquery and migration forms and continued
  query performance work.
- **Replication and operations.** Independent encrypted backup storage,
  verification, paired project checkpoint restore and incremental encrypted log
  shipping are implemented. Resumable archive followers pull bounded
  live segments over SSH, and an authenticated live checkpoint gives both
  stores a shared restore point. The checkpoint catalog retains verified
  archive pairs and restores the latest retained point at or before a
  requested time. The private fleet router supports request-driven
  failover with provider-confirmed fencing and planned cross-version
  handoff through a running ingress. Redundant production topology
  qualification is in development. Retained checkpoints can seed a
  replacement KV layout while the source shards serve requests. Verified
  checkpoint suffixes can catch that layout up to a later restore point.
  An authorized operator can freeze a source shard's writes and obtain
  its authenticated final checkpoint while reads continue.
  Operators with exclusive access to the authoritative stores can
  retire the old shards and activate the replacement after draining writes.
  Authenticated retirement receipts support activation when the original
  shard directories are on separate hosts. A Mac and Raspberry Pi drill
  verified the two-source cutover to an encrypted three-shard layout.
  Harbor ingress can adopt the activated layout when every replacement
  shard passes its authenticated readiness check.
  See the [checkpoint-based resharding guide](docs/SELF_HOSTED_SERVER.md#prepare-a-kv-layout-from-live-source-checkpoints).
  Harbor also provides [recovery alerts and a notification drill](deploy/harbor/README.md#deliver-harbor-alerts-to-an-operator-receiver).
  The [Redfish adapter](deploy/harbor/README.md#fence-a-physical-gateway-with-redfish)
  can verify that a dedicated physical gateway is off before a Ceph-backed transfer.
  A [manual Raspberry Pi power cut](docs/SCALE_TO_ZERO.md#physical-worker-power-cut-with-an-operator-confirmed-fence) verified physical worker recovery and durable write fencing.
- **Platforms and clients.** Rust, Node.js and Python clients share the service protocol and support fixed Document and SQL partitions. Windows support is planned. See the [SDK guide](sdk/README.md).

## Milestones

Progress on `main` on 2026-11-29, from [roadmap progress](docs/ROADMAP_PROGRESS.md):

| Step | Area | Progress |
| --- | --- | ---: |
| 1 | Correctness and foundations | 100% |
| 2 | Durable storage and core operations | 100% |
| 3 | Document model and queries | 100% |
| 4 | Embedded SQL subset | 100% |
| 5 | Secure service and project isolation | 100% |
| 6 | Performance and scalability | 99% |
| 7 | Replication and operations | 100% |
| 8 | Broader features and tooling | 99% |

Steps 1–3 cover all 419 items in their acceptance checklists. Steps 4 and
5 cover the documented SQL subset and service exit criteria. Percentages
describe evidence against the [roadmap](docs/ROADMAP.md). The storage
contract remains a requirement for future changes.

## Benchmarks

Each table shows a single measured workload. Engine versions, durability
settings, and client transport are listed with the results. See the
[feature comparison](docs/FEATURE_COMPARISON.md) for supported operations
and deployment models.

### SQL against SQLite and PostgreSQL

Warm analytical queries over 50,000 events and 64 lookup rows on macOS
(Apple M6, APFS). EMDA ordinary storage at `3e9df7d4` and SQLite run in
process. PostgreSQL uses prepared queries over a local socket.

| Query | EMDA p50 (ms) | SQLite 3.49.1 p50 (ms) | PostgreSQL 19.0 p50 (ms) |
| --- | ---: | ---: | ---: |
| Scan | 1.966 | 1.208 | 1.227 |
| Filter | 1.665 | 0.733 | 0.895 |
| Group | 1.977 | 3.316 | 2.326 |
| Join and group | 2.707 | 3.882 | 2.428 |
| Join and group, reversed inputs | 2.495 | 3.879 | 2.435 |

EMDA led grouping. SQLite led scan and filter, and PostgreSQL led the two
joins. The [analytical report](benchmarks/results/2026-11-29-sql-analytical-direct-slots/README.md#verification-of-the-integrated-revision)
includes cold NVMe scans, checkpoint storage, CPU, and peak memory.

A separate [row-store comparison](benchmarks/results/2026-11-29-pgrust-row-store/README.md)
on macOS used EMDA ordinary storage at `ed7c494f`. PostgreSQL and pgrust
used the same prepared client over a local socket.

| Operation | EMDA p50 (µs) | PostgreSQL 19.0 p50 (µs) | pgrust 0.4-beta p50 (µs) |
| --- | ---: | ---: | ---: |
| Primary-key read | 32.54 | 10.00 | 16.00 |
| Primary-key point join | 10.27 | 15.00 | 21.00 |
| Durable insert | 3,043.33 | 3,007.50 | 3,014.00 |
| Ten-update durable transaction | 3,995.94 | 3,885.50 | 3,852.00 |

### SQL with opt-in packed scans

EMDA `v0.3.1` and SQLite on Raspberry Pi 5 with NVMe ext4. A single client
commits a primary-key update, then checks a filter over 50,000 rows. SQLite
uses WAL with `synchronous=FULL`.

| Engine | Update p50 (ms) | Filter p50 (ms) | Pair p50 / p95 (ms) | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| EMDA ordinary | 1.201 | 9.590 | 10.793 / 12.436 | 22.76 | 17.80 |
| EMDA packed | 1.081 | 1.368 | 2.456 / 2.920 | 3.76 | 16.80 |
| SQLite 3.49.1 | 1.098 | 2.795 | 3.895 / 4.307 | 6.62 | 17.30 |

CPU and peak RSS cover the whole process. Packed EMDA led on the pair
median. Its six filters that triggered projection rollover took
7.18–7.57 ms each. See the
[release benchmark](benchmarks/results/2026-11-29-v031-pi-mixed/README.md)
and [later packed column measurements](benchmarks/results/2026-11-29-packed-column-reads/README.md).

### JSON documents against MongoDB, PostgreSQL, and SQLite

EMDA `v0.3.1` on Raspberry Pi 5 with NVMe ext4. Sixteen clients each make
durable replacements and nine verified indexed lookups per replacement.
EMDA and SQLite run in process. MongoDB uses journaled acknowledgements
and PostgreSQL uses synchronous commits. Both servers include Python client
and loopback costs.

| Engine | Operations/s | Replacement p50 / p95 (µs) | Indexed lookup p50 / p95 (µs) |
| --- | ---: | ---: | ---: |
| EMDA ordinary | 49,594 | 2,643.16 / 4,925.95 | 8.50 / 16.30 |
| EMDA checkpoint | 8,449 | 11,273.10 / 46,821.98 | 10.43 / 22.70 |
| SQLite 3.49.1 | 11,583 | 488.28 / 4,650.53 | 3.96 / 7.67 |
| MongoDB 9.0.8 | 2,882 | 5,287.30 / 13,343.14 | 4,612.06 / 12,218.40 |
| PostgreSQL 19.0 (JSONB) | 6,079 | 2,833.09 / 6,897.13 | 2,136.07 / 5,469.93 |

Ordinary EMDA had the highest throughput and SQLite had the lowest
replacement and lookup medians. The
[document report](benchmarks/results/2026-11-29-v031-documents-and-kv/README.md#documents)
includes one and three clients, the one-read mix, and resource data.

### Key-value against Redis, LMDB, and SQLite

**Economy scans on Linux.** On Atlas with a 64 MiB memory limit,
one million ordered key/value pairs took **33.93 s**, down from 250.38 s
(7.4× faster in this run). SQLite 3.49.1 took **8.51 s**. EMDA still
read 3,346 MiB from disk against SQLite’s 117 MiB and used 12.2 MiB
peak process RSS against 6.6 MiB. All three streams matched an
independent model. Database creation ran outside the memory limit.

**Concurrent durable writes.** With 16 clients on Pi 5, the default
Store completed 13,188 write/read pairs per second against 1,553 on
SQLite 3.54.1, with peak process RSS of 6.41 versus 10.14 MiB.
SQLite had the shorter median write at 466 µs versus 1,180 µs.
The [scan and contention report](benchmarks/results/2026-12-12-kv-scan-and-contention/README.md)
separates default and preallocated runs, includes three clients and
documents a rejected write optimization.

In 0.6.0, the in-memory index stores keys up to 22 bytes
inline. With four million 16-byte keys on a Mac, peak process memory
during index construction fell from 313 to 252 MiB. The
[paired benchmark](benchmarks/results/2026-12-02-kv-inline-medium-keys/README.md)
also covers durable Linux batches, short-key regressions and the remaining
SQLite write latency gap. The historical comparisons below use older builds.

EMDA `v0.3.1` on the same Pi. Sixteen clients each write 1,000 distinct
keys with 64-byte values and verify an immediate read after every durable
write. Redis uses AOF with `appendfsync=always` over local TCP. LMDB uses
synchronous data and metadata writes through its Python binding. SQLite
uses WAL with `synchronous=FULL`.

| Engine | All clients finished (s) | Write p50 / p95 (µs) | Read p50 / p95 (µs) |
| --- | ---: | ---: | ---: |
| EMDA ordinary | 2.163 | 2,187.98 / 2,374.83 | 1.48 / 2.67 |
| SQLite 3.54.1 | 9.954 | 463.07 / 1,119.03 | 4.33 / 7.04 |
| LMDB 1.0.2 | 16.661 | 16,427.59 / 32,973.59 | 4.17 / 15.44 |
| Redis 8.12.0 | 5.319 | 2,552.16 / 3,427.05 | 2,554.98 / 3,410.33 |

EMDA finished the 16-client run first. SQLite had the lowest individual
write median at 16 clients and finished the single-client run first.
The [version-pinned KV report](benchmarks/results/2026-11-29-current-durable-kv/README.md)
includes other client counts, write-only and atomic batches, resource
use, and raw samples. The [fixed-capacity KV experiment](benchmarks/results/2026-11-29-preallocated-kv-store/README.md)
and [commit phase measurements](benchmarks/results/2026-11-29-kv-commit-phases/README.md)
report follow-up benchmark and recovery results. The [Linux small-write collection update](benchmarks/results/2026-11-29-v3-small-write-collection/README.md)
reduced the 16-client mixed window from 2.259 to 1.230 seconds in its
paired test.

The preallocated Store control was also measured on Pi 5 NVMe with 16
clients, against the same pinned engines and durability settings. The
mixed workload writes and immediately reads 65,536 keys. The batch
workload writes 4,096,000 keys in atomic groups of 1,000.

| Engine | Mixed completion (s) | Batch throughput (keys/s) | Batch write p50 / p99 (ms) |
| --- | ---: | ---: | ---: |
| EMDA preallocated control | 3.630 | 651,925 | 24.174 / 38.049 |
| SQLite 3.54.1 | 100.326 | 325,516 | 2.769 / 333.108 |
| LMDB 1.0.2 | 103.794 | 297,259 | 50.438 / 163.987 |
| Redis 8.12.0 over TCP | 31.201 | 272,467 | 53.260 / 152.393 |

EMDA led batch throughput and p99 in this fixture. SQLite led batch
write p50 and reached 17.52 MiB peak RSS versus 660.81 MiB for EMDA.
SQLite also led mixed write p50 at three and sixteen clients in the
original 1,000-request-per-client matrix. See the
[mixed scale results](benchmarks/results/2026-11-30-kv-mixed-scale-4096/README.md),
[batch scale results](benchmarks/results/2026-11-29-kv-batch-scale/README.md)
and [short-workload results](benchmarks/results/2026-11-29-kv-selective-matched/README.md)
for per-request percentiles, resource use, and exact reopen verification.

At 262,144 mixed keys, the preallocated EMDA control finished in
26.119 seconds. Redis over TCP was the closest competing completion
time at 310.659 seconds. SQLite still led the per-write median.
The [larger mixed report](benchmarks/results/2026-11-30-kv-mixed-scale-16384/README.md)
covers both rounds and the verified resume.

An [experimental compact index run](benchmarks/results/2026-11-30-kv-x86-index-scale/README.md)
on Linux x86 cut peak process memory by 20% at 4,096,000 keys.
Its 16-client mixed write p99 increased. On
[Pi 5 NVMe](benchmarks/results/2026-11-30-kv-pi-compact-scale/README.md),
compact locations alone reduced peak memory by 10.9% at the same scale
and increased batch throughput by 2.9%. Three-client mixed write p99
increased. The [default Store comparison](benchmarks/results/2026-11-30-kv-default-store-index/README.md)
reproduced the memory savings on Linux x86 and measured higher 4-million-key
batch write p99 with both experimental indexes.
The [x86 matched comparison](benchmarks/results/2026-11-30-kv-atlas-matched/README.md)
verified the same single-client leads and the remaining 3- and 16-client
write-median gaps against SQLite. The [latency tail and sync report](benchmarks/results/2026-11-30-kv-sync-and-latency-tails/README.md)
shows how frequently long waits occur alongside these medians.

On Pi 5, the [sync probe](benchmarks/results/2026-11-30-kv-pi-sync-cost/README.md)
measured a 0.468 ms median for EMDA's two parallel syncs in the fastest
16-client round, compared with 0.453 ms for SQLite's WAL sync. A
[separate queue-policy screen](benchmarks/results/2026-11-30-kv-pi-queue-screen/README.md)
reduced EMDA's 16-client write p99 from 3.158 to 1.378 ms in the
screening fixture. Its 3-client p99 increased from 1.895 to 1.983 ms.
In the [pinned confirmation](benchmarks/results/2026-11-30-kv-pi-matched-confirmation/README.md),
the experimental policy finished ahead of all three competitors in
all rounds. SQLite led the 16-client write median at 0.464 ms versus
0.563 ms, and the experiment's write p99 rose relative to the EMDA
control. The run verified 500,000 exact key/value pairs.

A later [inline-queue comparison](benchmarks/results/2026-11-30-kv-pi-inline-queue-matched/README.md)
on Pi 5 confirmed two of the four KV targets. The experimental build
won the single-client write median in all five rounds (0.473 ms against
LMDB's 0.999 ms) and finished the single-client workload in 0.488 s
against SQLite's 0.975 s. SQLite won the 16-client write median in all
five rounds (0.464 ms against 0.559 ms) and the three-client write median
in ten of eleven rounds in the
[follow-up](benchmarks/results/2026-11-30-kv-pi-queue-three-client-repeat/README.md).
EMDA completed every paired workload first at all three client counts.

The [completion cleanup trial](benchmarks/results/2026-11-30-kv-completion-cleanup/README.md)
lowered the 16-client write median slightly and increased the read
p95. A [three-client repeat against SQLite](benchmarks/results/2026-11-30-kv-completion-cleanup-matched/README.md)
kept the lower EMDA write p99 in all fifteen rounds. SQLite led the
write median in fourteen. The [ext4 data-journal trial](benchmarks/results/2026-11-30-kv-ext4-data-journal/README.md)
recovered the interrupted cuts in software replay, with a higher write
median in a separate VM benchmark.

The [one-inode prototype](benchmarks/results/2026-11-30-kv-one-inode/README.md)
reduced the Pi 5 sixteen-client median from 0.561 to 0.539 ms. SQLite
led that median at 0.461 ms. The [repeat and scale report](benchmarks/results/2026-11-30-kv-one-inode-repeat-scale/README.md)
measured a three-client p50 lead over SQLite in 13 of 21 rounds, with
a 3.4 µs median paired difference. At 4.096 million batch keys the
prototype reached 667,836 keys/s versus 324,006 for SQLite.
SQLite retained lower batch p50 and peak RAM. The new layout is
experimental. A [single-file rollback test](benchmarks/results/2026-11-30-kv-single-inode-rollback/README.md)
demonstrated loss that the existing independent boundary detected.
The prototype is unsuitable as a replacement for that preallocated mode.

A [matched x86 Atlas run](benchmarks/results/2026-11-30-kv-one-inode-atlas/README.md)
verified 500,000 reopened pairs and repeated the single-client wins
against the three pinned competitors. SQLite retained its sixteen-client
write-median lead. See the report for embedded and TCP conditions.

With the independent commit boundary, a [Pi 5 queue trial](benchmarks/results/2026-11-30-kv-protected-pending-view/README.md)
completed all paired workloads ahead of SQLite and verified 532,000 reopened
pairs. SQLite still led median write latency in all seven rounds at both
three clients (0.472 vs 0.487 ms) and sixteen clients (0.460 vs 0.558 ms).

The [matched Atlas scale-up](benchmarks/results/2026-11-30-kv-independent-atlas-scale/README.md)
compared writes of 8,192,000 keys in atomic batches. The experimental
compact index handled 571,965 keys/s at 663 MiB peak RAM, while
the EMDA control handled 591,772 keys/s at 1,374 MiB. Both led
SQLite, LMDB, and Redis on completion. SQLite retained the fastest
individual batch median and the lowest peak RAM.

In a [Pi 5 atomic-batch comparison](benchmarks/results/2026-11-30-kv-batch-engine-pi/README.md),
reusing encoded child offsets raised throughput from 668,588 to 691,550
keys/s at 2,048,000 keys. Every paired batch median and completion window
improved. The single-key write median targets remain separate.

The [latest pinned Pi single-key match](benchmarks/results/2026-11-30-kv-recovery-pinned/README.md#single-key-comparison)
verified 700,000 reopened pairs. Current EMDA led all paired
completion measurements and all single-client write medians.
SQLite led six of seven three-client medians and all seven
sixteen-client medians.

At 4,096,000 keys the [current Pi batch matrix](benchmarks/results/2026-11-30-kv-recovery-pinned/README.md)
measured 683,392 keys/s and 702 MiB peak RAM for EMDA. EMDA led
all paired competitor completion measurements. SQLite led the
batch median and used 12.53 MiB peak RAM.

An [experimental compact index location](benchmarks/results/2026-11-30-kv-current-compact-location/README.md)
cut preallocated batch peak RAM from 624 to 564 MiB on Pi 5 and
636 to 572 MiB on Atlas. Throughput rose 1.4% on Pi and fell 2.2%
on Atlas. In Pi single-key writes, SQLite led the three- and
sixteen-client medians in all seven rounds.

An [inline short-key experiment](benchmarks/results/2026-11-30-kv-current-inline-index/README.md)
cut the 4,096,000-key Atlas preallocated peak from 646 to 345 MiB
and raised batch throughput 2.8%. On Pi 5, peak RAM fell from
671 to 358 MiB and batch throughput fell 5.1%.

The [packed short-key index](benchmarks/results/2026-11-30-kv-packed-current/README.md)
adopted on the development branch reached 834,481 keys/s and 349 MiB at
4,096,000 keys on Atlas. On Pi it reached 779,638 keys/s and
372 MiB, versus 661,771 keys/s and 693 MiB for the control.
Atlas's sequential-key three-client write median rose. With 4,096,000
permuted keys on Atlas, throughput rose 59.9% with 8-byte keys
and 9.5% with mixed 8- and 16-byte keys. Peak RAM fell 45.2%
and 37.5%, respectively.
In the Pi single-key match, the packed build led every paired
completion. SQLite led the paired write median by 7.08 µs
at three clients and 84.91 µs at sixteen.
The [RyzenServer single-key match](benchmarks/results/2026-11-30-kv-packed-ryzen-point/README.md)
repeated both results. Packed EMDA finished every paired run sooner
and led write p99. SQLite led the paired write median by 32.32 µs
at three clients and 191.93 µs at sixteen.

The [current Pi 5 single-key repeat](benchmarks/results/2026-11-30-kv-current-refresh-mixed/README.md)
verified all 700,000 pairs after reopening. With sixteen clients,
EMDA reached 25,121 keys/s and SQLite reached 1,583 keys/s.
EMDA led every paired completion against all three competitors.
SQLite still led the paired write median by 22.60 µs at three
clients and 88.72 µs at sixteen.

In an [8,192,000-key RyzenServer match](benchmarks/results/2026-11-30-kv-ryzen-matched-scale/README.md)
the current engine reached 1.03 million keys/s and led all paired
batch completion and p99 measurements. SQLite led the batch median.

In the [16,384,000-key RyzenServer match](benchmarks/results/2026-11-30-kv-packed-ryzen-16m/README.md),
the packed index raised throughput from 968,888 to 1,122,501 keys/s
and reduced peak RAM from 2,604 to 1,301 MiB. It led every paired
completion and p99 against SQLite, LMDB and Redis TCP. SQLite led
every paired batch median. All 15 cases verified 245,760,000 pairs.

In the [32,768,000-key RyzenServer match](benchmarks/results/2026-11-30-kv-ryzen-32m/README.md),
EMDA reached 820,018 keys/s, about 2.29× SQLite, 2.69× LMDB, and
2.40× Redis TCP. It led every paired completion and batch write
p99. SQLite led every batch write median and used the least RAM.
All 12 cases verified 393,216,000 pairs after reopening or restart.

The [RyzenServer reopen diagnostic](benchmarks/results/2026-11-30-kv-reopen-phases/README.md)
measured short-key replay separately from full value verification.
The replay optimization reduced median reopen time from 1.84 to
1.10 seconds at 4,096,000 keys across three paired rounds, and from
15.00 to 9.62 seconds in one 32,768,000-key pair. Every run verified
all stored key/value pairs.

In the [4,096,000-key Pi 5 repeat](benchmarks/results/2026-11-30-kv-current-refresh-scale/README.md),
the current build reached 779,350 keys/s, 2.45× SQLite's 317,759 keys/s.
EMDA led completion and batch write p99 in every paired run against
SQLite, LMDB, and Redis TCP. SQLite led every paired batch median.
All 15 cases verified 61,440,000 pairs after reopening.

The [Pi 5 sync diagnostic](benchmarks/results/2026-11-30-kv-pi-marker-and-poll/README.md)
tested changes to the separate commit-boundary write and submission
of the two file syncs. The existing parallel buffered path remains
the benchmark configuration for the three- and sixteen-client
single-key write median targets.
In the [direct-log follow-up](benchmarks/results/2026-11-30-kv-pi-direct-log/README.md),
the commit-boundary file stayed buffered. Direct I/O on the log
raised the paired median for both group sizes.

The [Pi 5 short-key commit experiment](benchmarks/results/2026-11-30-kv-commit-inline-keys/README.md)
measured 7.7% higher batch throughput and 13.0% lower process CPU
at 4,096,000 keys, with 8.1% higher peak RSS. The three-client
single-key median regressed. The report records the candidate
separately from the production benchmark.

The [batch-only follow-up](benchmarks/results/2026-11-30-kv-batch-inline-keys/README.md)
improved large-batch throughput by 5.1% and lost all five paired
sixteen-client single-key medians to the EMDA control. A
[separate-ring sync experiment](benchmarks/results/2026-11-30-kv-pi-split-ring/README.md)
also favored the existing parallel file sync path on Pi 5.

The [queue notification experiment](benchmarks/results/2026-11-30-kv-notify-after-unlock/README.md)
lowered the sixteen-client paired write median by 7.41 µs against
the current EMDA build. SQLite led by 80.03 µs. The report also
records the smaller-group and large-batch regressions.
The [large-group follow-up](benchmarks/results/2026-11-30-kv-gated-notify-unlock/README.md)
reduced sixteen-client process CPU and raised pooled write p99.
It won four of eight paired write medians against the same-binary control.

The [single-lock admission trial](benchmarks/results/2026-11-30-kv-tiny-single-admission/README.md)
split the eight three-client write median rounds with SQLite, which
led by 4.41 µs at the paired median. At sixteen clients SQLite led
by 90.01 µs. The published engine retains the existing admission path.

The [Cortex-A76 and ThinLTO trial](benchmarks/results/2026-11-30-kv-pi-a76-thin-lto/README.md)
lowered the sixteen-client paired write median by 15.28 µs against
standard EMDA and raised the three-client median by 18.98 µs.
SQLite led both write medians. The default release profile stays in place.
The [profile-guided build trial](benchmarks/results/2026-11-30-kv-pi-pgo/README.md)
lowered the sixteen-client paired write median by 7.04 µs against
standard EMDA and raised the three-client median by 6.09 µs.
At 4,096,000 keys it reached 798,979 keys/s, with lower CPU and RSS.

In the separate [authenticated TLS service comparison](benchmarks/results/2026-11-30-kv-tls-session/README.md),
sixteen clients reached 4,344 keys/s with a persistent EMDA session,
2,546 with persistent Redis TLS, and 517 with one TLS connection per
EMDA request. EMDA sessions led completion at every tested concurrency.
Redis led three-client write p50 and p99. All 27 cases verified
180,000 exact pairs after restart.

In a [follow-up TLS comparison](benchmarks/results/2026-11-30-kv-tls-point-record/README.md),
direct single-key records used 21.7% less log space. With sixteen
clients the direct path reached 3,849 keys/s against 3,573 for the
prior EMDA path and 2,334 for Redis in the same test. At one and
three clients the EMDA write median rose.

[Contiguous batch recovery](benchmarks/results/2026-11-30-kv-batch-recovery/README.md)
lowered time to reopen and verify 4,096,000 keys on Atlas and Pi
in every paired run on both Store paths. The same trials record
write p99 and peak memory trade-offs.

The [full performance record](docs/PERFORMANCE.md) includes the benchmark
index, historical comparisons, and additional write, recovery, and
replication measurements. MySQL and MariaDB are still unmeasured.

## Durability evidence

- **Physical power cut.** One Raspberry Pi 5 run on NVMe with ext4
  recovered all 497 acknowledged atomic batches.
  [Power-cut test](benchmarks/results/2026-11-26-physical-power-cut/README.md)
- **Off-host restore.** A backup made on macOS restored and verified on a
  separate Linux host. A later encrypted restore from AtlasServer to
  RyzenServer verified the destination's storage limit.
  [Restore test](benchmarks/results/2026-11-26-offhost-store-backup-restore/README.md)
- **Harbor handoff.** AtlasServer recovered acknowledged KV, document and
  SQL data after a Raspberry Pi worker lost write access to its disk.
  [Fleet drill](docs/SCALE_TO_ZERO.md#multi-host-ownership-contract)

Each drill covers its documented configuration and failure conditions.

## Project records

- [Documentation index](docs/README.md)
- [Architecture](docs/ARCHITECTURE.md) and [failure coverage](docs/FOUNDATION_FAILURE_MATRIX.md)
- [Benchmark catalog](docs/BENCHMARKS.md) and [comparison method](docs/COMPARISON_METHOD.md)
- [Changelog](CHANGELOG.md) and [release policy](docs/VERSIONING.md)
- [Previous README snapshot](README_HISTORY.md) and [maintainer handoff](docs/MAINTAINER_HANDOFF.md)
- [Contributing](CONTRIBUTING.md)

## License

EMDA-DB and its Node.js and Python clients use the source-available
[EMDA-DB License 1.0](LICENSE). It retains the patent grant, patent litigation
clause and redistribution requirements of Apache 2.0, with an additional
restriction in Section 10. Anthropic and the related parties defined there
receive no rights under this license. Independent users may choose their own
tools for their own purposes as described in Section 10(d).

Earlier revisions distributed under Apache-2.0 or MITNC-1.0 retain their
original terms. See [NOTICE](NOTICE) for attribution and third-party notices.

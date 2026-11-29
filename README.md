# EMDA-DB

[![CI](https://github.com/Eta06/EMDA-DB/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Eta06/EMDA-DB/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Version 0.3.1, experimental](https://img.shields.io/badge/version-0.3.1%20experimental-orange.svg)](https://github.com/Eta06/EMDA-DB/releases/tag/v0.3.1)
[![MSRV 1.85](https://img.shields.io/badge/rust-1.85%2B-informational.svg)](Cargo.toml)

EMDA-DB is a Rust database for **macOS and Linux**, available as an embedded
library or a standalone network service. Its transactional engine supports
ordered byte keys, indexed JSON documents, and a documented SQL subset.

**Experimental source version.** Build from source on macOS or Linux.
The Rust API and disk formats can change before 1.0. See the
[versioning and migration policy](docs/VERSIONING.md).

## Quick start

With Rust 1.85 or newer:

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

## How it compares

The [paired row-store benchmark](benchmarks/results/2026-11-29-pgrust-row-store/README.md)
compares EMDA with PostgreSQL 19.0 and pgrust 0.4-beta and publishes raw samples.
The [durable write matrix](benchmarks/results/2026-11-29-durable-sql-writes/README.md)
adds SQLite, single and three-client commits, 1,000-row atomic batches,
and embedded CPU and peak memory measurements.
The [TLS certificate benchmark](benchmarks/results/2026-11-29-tls-certificate-cpu/README.md)
compares RSA-2048 and ECDSA P-256 for authenticated requests and durable SQL
writes over the same hybrid key exchange.
The [atomic-batch allocation comparison](benchmarks/results/2026-11-29-batch-index-publication/README.md)
measures allocator requests, peak RSS and durable write latency.
The [capped server group-commit comparison](benchmarks/results/2026-11-29-quota-group-commit/README.md)
covers separate one-row commits and repeated 64-row atomic inserts over hybrid TLS.
The [scaling comparison](benchmarks/results/2026-11-29-capped-server-scaling/README.md)
extends those workloads through 16 clients and reports peak worker memory.
The [TLS handler comparison](benchmarks/results/2026-11-29-tls-handler-reuse/README.md)
measures CPU and thread creation after enabling bounded handler reuse.
The [vectored TLS comparison](benchmarks/results/2026-11-29-tls-vectored-writes/README.md)
measures socket calls and CPU after sending queued TLS records together.
The [TLS readiness comparison](benchmarks/results/2026-11-29-tls-ready-io/README.md)
measures deadline-aware I/O that waits only when the socket would block.
The [TLS reply and close comparison](benchmarks/results/2026-11-29-tls-reply-close/README.md)
measures socket writes, server CPU and peak memory when the reply and TLS close alert flush together.
The [document allocation comparison](benchmarks/results/2026-11-29-document-key-allocation/README.md)
reports allocation, CPU, peak RSS and a Raspberry Pi comparison with SQLite WAL/FULL.
The [SQL integer decoding comparison](benchmarks/results/2026-11-29-sql-integer-decoding/README.md)
measures warm analytical queries and process CPU and memory on macOS and Raspberry Pi.
The [cold log-cache comparison](benchmarks/results/2026-11-29-sql-cold-log-cache/README.md)
measures NVMe reads and analytical latency with the same open store on Raspberry Pi.
The [shared aggregate column comparison](benchmarks/results/2026-11-29-shared-aggregate-column/README.md)
measures repeated single-column SQL aggregates on macOS and Raspberry Pi.
The [cold PostgreSQL comparison](benchmarks/results/2026-11-29-sql-cold-postgres/README.md)
compares four verified cold and warm analytical queries on the same Pi and NVMe filesystem.
The [cold SQLite comparison](benchmarks/results/2026-11-29-sql-cold-sqlite/README.md)
measures the same queries in process and reports storage reads, CPU and peak RSS.
The [selective UTF-8 validation experiment](benchmarks/results/2026-11-29-flat-utf8-scan/README.md)
reduced Pi analytical CPU and slowed three-client document throughput.
The [schema-guided SQL follow-up](benchmarks/results/2026-11-29-schema-guided-utf8/README.md)
preserves generic document validation and reduces analytical CPU on both hosts.
The [integer SQL key comparison](benchmarks/results/2026-11-29-integer-sql-key-encoding/README.md)
measures key encoding, analytical CPU, point reads, and durable writes against SQLite.
The [schema-guided join comparison](benchmarks/results/2026-11-29-sql-join-layout/README.md)
measures join CPU and latency against SQLite and reports a separate macOS memory probe.
The [chunked hash join comparison](benchmarks/results/2026-11-29-sql-hash-join-arena/README.md)
measures resident memory during repeated joins and verifies result and latency controls.
The [analytical SQL direct-slot comparison](benchmarks/results/2026-11-29-sql-analytical-direct-slots/README.md)
measures scan and grouping improvements against SQLite and PostgreSQL.
The [SQL scan and filter follow-up](benchmarks/results/2026-11-29-sql-scan-review/README.md)
measures cold and warm latency, CPU, and physical reads against SQLite.
The [SQLite scan anatomy and packed storage experiment](benchmarks/results/2026-11-29-sql-packed-scan/README.md)
explains the physical read gap and records compact SQL and Store-level prototypes.
The [SQL transaction block experiment](benchmarks/results/2026-11-29-sql-block-transactions/README.md)
measures verified packed scans, snapshot validation, and reuse across ordinary SQL transactions.
The [persistent SQL block experiment](benchmarks/results/2026-11-29-sql-persistent-blocks/README.md)
measures a verified file and log-suffix merge after reopening the ordinary store.
The [automatic block refresh experiment](benchmarks/results/2026-11-29-sql-persistent-refresh/README.md)
measures an incremental query refresh immediately after each durable two-row commit.
The [packed SQL rollover experiment](benchmarks/results/2026-11-29-sql-block-rollover/README.md)
measures steady-state latency and the cost of rebuilding when the overlay fills.
The [managed SQL block experiment](benchmarks/results/2026-11-29-sql-managed-blocks/README.md)
verifies authenticated replacement, restart, and disk-full behavior after a rebuild.
The [embedded packed SQL comparison](benchmarks/results/2026-11-29-sql-packed-api/README.md)
measures the opt-in API against SQLite on warm macOS and cold and warm Raspberry Pi NVMe.
The [durable update and packed rollover comparison](benchmarks/results/2026-11-29-sql-packed-mixed/README.md)
measures verified update-and-filter pairs and the cost of publishing a new projection.
The [four-reader packed comparison](benchmarks/results/2026-11-29-sql-packed-concurrent/README.md)
measures shared refresh latency after durable batches and verifies concurrent snapshot behavior.
The [overlapping writer and reader comparison](benchmarks/results/2026-11-29-sql-packed-overlap/README.md)
measures successful reads, transaction conflicts, and durable writes against SQLite.
The [hybrid TLS SQL plan comparison](benchmarks/results/2026-11-29-tls-sql-plan-cache/README.md)
measures repeated authorized queries, their server CPU cost, and a syntax-miss control.
The [authenticated packed TLS comparison](benchmarks/results/2026-11-29-tls-packed-sql/README.md)
measures the server opt-in for verified projections and checks fallback after writes.
The [timed packed refresh comparison](benchmarks/results/2026-11-29-tls-packed-refresh/README.md)
measures post-write reads with verified updates applied in memory.
The [background packed rollover comparison](benchmarks/results/2026-11-29-tls-packed-rollover/README.md)
measures recovery of packed reads after the overlay reaches its limit.
The [packed worker wakeup comparison](benchmarks/results/2026-11-29-tls-packed-wakeup/README.md)
measures the publication phases and how promptly background rebuilds begin.
The [Linux rollover contention comparison](benchmarks/results/2026-11-29-tls-packed-contention/README.md)
measures publication and request tails with two simultaneous writers.
The [witnessed-range comparison](benchmarks/results/2026-11-29-tls-packed-witness-boundary/README.md)
measures write contention after moving packed log inspection outside the writer barrier.
The [packed snapshot comparison](benchmarks/results/2026-11-29-tls-packed-snapshot/README.md)
measures publication while writes are still committing.
The [packed overlay comparison](benchmarks/results/2026-11-29-tls-packed-overlay/README.md)
measures batched refresh and row sharing during concurrent writes.
The [packed rollover interruption drill](benchmarks/results/2026-11-29-tls-packed-crash/README.md)
checks acknowledged writes and artifact recovery on either side of file replacement.
The [sixteen-client SQL range check](benchmarks/results/2026-11-29-sql-range-admission/README.md)
verifies disjoint writes and complete reads during packed rollover.
The [v0.3.1 Raspberry Pi verification](benchmarks/results/2026-11-29-v031-pi-mixed/README.md)
compares durable embedded writes and filters against SQLite on NVMe.
The [Pi packed recovery rehearsal](benchmarks/results/2026-11-29-packed-power-rehearsal/README.md)
checks recovery and off-host evidence on either side of packed file replacement.
The [v0.3.1 document and KV comparison](benchmarks/results/2026-11-29-v031-documents-and-kv/README.md)
compares durable workloads against five other engines with up to 16 clients.
The [packed column comparison](benchmarks/results/2026-11-29-packed-column-reads/README.md)
measures selective aggregates and full-column controls on macOS and Pi.
The [join group-key comparison](benchmarks/results/2026-11-29-join-group-key-reuse/README.md)
measures grouping after joins on both storage backends on macOS and Raspberry Pi.
The [streamed aggregate join comparison](benchmarks/results/2026-11-29-streamed-aggregate-joins/README.md)
measures latency and peak process memory when grouping consumes rows directly.
The [durable KV scaling comparison](benchmarks/results/2026-11-29-durable-kv-sixteen-clients/README.md)
compares EMDA-DB, SQLite, LMDB and Redis on Raspberry Pi through 16 clients.
The [mixed KV benchmark](benchmarks/results/2026-11-29-mixed-durable-kv/README.md)
adds a checked read after each durable write and reports read latency separately.
The [request CPU comparison](benchmarks/results/2026-11-29-project-request-cpu/README.md)
measures the cost of opt-in per-project request CPU counters in a shared worker.
The [read-heavy document matrix](benchmarks/results/2026-11-29-read-heavy-document-matrix/README.md)
compares indexed reads and durable replacements through 16 clients across
EMDA, SQLite, MongoDB and PostgreSQL, including CPU and peak RSS.
The [replication fanout comparison](benchmarks/results/2026-11-29-replication-fanout/README.md)
measures source writes, CPU, peak RSS and durable catch-up with up to two remote follower hosts.
It also measures how page capacity, log growth, SSH reuse and follower pacing affect catch-up.
Paired tests measure the optimized page apply on the Pi and through the two-follower replication pipeline.
The [Python TCP comparison](benchmarks/results/2026-11-29-python-tcp-nodelay/README.md)
measures short status requests and durable SQL commits before and after disabling Nagle's algorithm.
The [Python partition read comparison](benchmarks/results/2026-11-29-python-partition-fanout/README.md)
measures ordered SQL reads across two and three remote workers, including
throughput, CPU and RAM with up to twelve concurrent callers.

EMDA-DB supports embedded and client–server deployment. The server uses
the EMDA protocol, and SQL follows the documented subset. The
[feature comparison](docs/FEATURE_COMPARISON.md) compares operations and
deployment models, with sources.

Representative same-session results at `c7ac663d` on macOS (Apple M6,
APFS), with PostgreSQL 19.0, the newest stable release on the measurement
date. EMDA and SQLite run in process; PostgreSQL is a local server reached
over a Unix socket, whose round trip alone took 9–14 µs. All three sync
every acknowledged write to the drive and run serializable transactions.
Values are p50 over two runs:

| Operation | EMDA | SQLite | PostgreSQL 19.0 |
| :-- | --: | --: | --: |
| `COUNT(*)` over 10,000 rows | 34–123 µs | 2.8–4.7 µs | 362–368 µs |
| Ten point UPDATEs in one transaction | 1.17–3.97 ms | 1.43–3.95 ms | 3.99 ms |
| Primary-key SELECT | 22.5–25.5 µs | 12.0–13.6 µs | 11–15 µs |
| One-row UPDATE | 3.97–3.99 ms | 3.05 ms | 3.96–3.97 ms |
| Ten-row index range | 55–59 µs | 13.0–13.5 µs | 19–20 µs |
| Predicate scan of 10,000 rows | 2.62–3.08 ms | 0.52–0.80 ms | 0.49–0.69 ms |
| `SUM(...) WHERE` over 10,000 rows | 1.67–2.19 ms | 0.25–0.46 ms | 0.34 ms |
| Three-table join with `LIMIT` | 45–252 µs | 8.0–14.7 µs | 36–39 µs |

EMDA counts rows faster than PostgreSQL, and in one of the two runs had
the fastest ten-update transaction. It is slower than the fastest engine on
the other operations shown. Its durable single-row writes are within about
1.3× of SQLite. PostgreSQL 17.12 results from the same day remain as a
historical baseline.

[Performance results](docs/PERFORMANCE.md) has the full SQL table, the
historical byte-key matrix across ten engines, document operations,
transactions and recovery, with links to raw results. MySQL and MariaDB
have not been measured; the latest MongoDB and Redis results are the
historical document and byte-key baselines.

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

Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE).

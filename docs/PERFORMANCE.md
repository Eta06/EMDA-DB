# Performance results

Each table compares engines within one recorded workload, at the revision
and on the host its report names. Follow the report links for engine
settings, raw samples and reproduction instructions; the
[benchmark catalog](BENCHMARKS.md) describes how results are recorded and
the [comparison method](COMPARISON_METHOD.md) how adapters are matched.
Historical tables describe the build they measured, not current `main`.
Wins and losses are both shown. No result here is a general ranking.

MySQL and MariaDB have no results in any table on this page. No valid
measurement of either has been recorded.

## SQL against SQLite and PostgreSQL 19.0

Same-session run at `c7ac663d` on macOS (Apple M6, APFS), with PostgreSQL
19.0, the newest stable release on the measurement date. EMDA and SQLite
run in process; PostgreSQL is a local server reached through `pgbench` 19.0
with prepared statements over a private Unix socket. Its first row is that
round trip alone (`SELECT 1`), which is included in every other PostgreSQL
figure. All three sync every acknowledged write through to the drive
(`F_FULLFSYNC`, SQLite `fullfsync`, PostgreSQL `fsync_writethrough`) and
run serializable transactions. p50 ranges over two runs and both EMDA
backends.

| Workload | EMDA | SQLite | PostgreSQL 19.0 | Fastest p50 |
| --- | ---: | ---: | ---: | --- |
| Socket round trip (`SELECT 1`) | — | — | 9–14 µs | PostgreSQL only |
| Primary-key SELECT | 22.5–25.5 µs | 12.0–13.6 µs | 11.0–15.0 µs | PostgreSQL |
| One-row INSERT | 3.94 ms–3.95 ms | 3.01 ms–3.02 ms | 3.05 ms–3.14 ms | SQLite |
| One-row UPDATE | 3.97 ms–3.99 ms | 3.05 ms | 3.96 ms–3.97 ms | SQLite |
| One-row DELETE | 3.97 ms–3.99 ms | 3.03 ms–3.06 ms | 3.97 ms–3.98 ms | SQLite |
| Ten point UPDATEs in one transaction | 1.17 ms–3.97 ms | 1.43 ms–3.95 ms | 3.99 ms | EMDA |
| Predicate scan of 10,000 rows | 2.62 ms–3.08 ms | 520–800 µs | 488–694 µs | PostgreSQL |
| Indexed equality (EMDA `CheckpointStore`) | 33.8–35.4 µs | 15.5–16.0 µs | 20.0 µs | SQLite |
| Ten-row index range (EMDA `CheckpointStore`) | 55.3–58.5 µs | 13.0–13.5 µs | 19.0–19.5 µs | SQLite |
| Insert with one index (EMDA `CheckpointStore`) | 3.89 ms–3.90 ms | 3.94 ms–3.95 ms | 3.02 ms–3.92 ms | PostgreSQL |
| Insert with three indexes (EMDA `CheckpointStore`) | 3.99 ms | 3.97 ms–3.98 ms | 3.89 ms–3.95 ms | PostgreSQL |
| `COUNT(*)` | 34.2–123 µs | 2.8–4.7 µs | 362–368 µs | SQLite |
| `SUM(...) WHERE` | 1.67 ms–2.19 ms | 252–461 µs | 340–341 µs | SQLite |
| `GROUP BY` over 100 groups | 1.93 ms–2.39 ms | 1.28 ms–1.98 ms | 693–704 µs | PostgreSQL |
| Point join | 4.6–14.0 µs | 1.4–2.4 µs | 13.0–14.0 µs | SQLite |
| One-to-many join | 6.0–19.4 µs | 1.8–3.0 µs | 11.0–11.5 µs | SQLite |
| Join of one team's users, ordered | 44.9–123 µs | 9.9–18.6 µs | 31.5–33.5 µs | SQLite |
| Three-table join with `LIMIT` | 45.4–252 µs | 8.0–14.7 µs | 36.0–39.0 µs | SQLite |

EMDA beat PostgreSQL on `COUNT(*)` in every sample. In one of the two runs
EMDA's `Store` had the fastest ten-update transaction (1.17 ms, against
1.43 ms for SQLite and 3.99 ms for PostgreSQL) and beat PostgreSQL on the
point and one-to-many joins. Every other workload was slower on EMDA than
on the fastest engine. The indexed rows ran on EMDA's `CheckpointStore`
only.
[Report, per-run detail, workload differences and raw results](../benchmarks/results/2026-11-28-sql-sqlite-postgresql-19/README.md)

### Historical: SQL with PostgreSQL 17.12 at `75f07870`

Same-session run at `75f07870` (engine code identical to `12e6de8f`) on
macOS (Apple M6, APFS). EMDA and SQLite run in process; PostgreSQL 17.12 is
a local server reached through `pgbench` with prepared statements over a
private Unix socket, so its figures include the protocol round trip. All
three sync every acknowledged write through to the drive (`F_FULLFSYNC`,
SQLite `fullfsync`, PostgreSQL `fsync_writethrough`) and run serializable
transactions. p50 ranges over two runs and both EMDA backends.

| Workload | EMDA | SQLite | PostgreSQL 17 | Fastest |
| --- | ---: | ---: | ---: | --- |
| Primary-key SELECT | 24–27 µs | 12.5–13.8 µs | 12 µs | PostgreSQL, SQLite |
| One-row INSERT | 3.90–3.95 ms | 3.80 ms | 2.06–3.71 ms | PostgreSQL |
| One-row UPDATE | 3.94–3.97 ms | 3.05–3.13 ms | 1.01–3.00 ms | PostgreSQL |
| One-row DELETE | 3.91–3.99 ms | 3.17–3.24 ms | 1.10–2.20 ms | PostgreSQL |
| Ten point UPDATEs in one transaction | 3.97–3.98 ms | 3.97 ms | 2.83–3.99 ms | PostgreSQL |
| Predicate scan of 10,000 rows | 2.50–3.15 ms | 0.95–1.17 ms | 0.68–0.70 ms | PostgreSQL |
| Indexed equality (EMDA `CheckpointStore`) | 37–40 µs | 15.4–16.0 µs | 16.0–19.5 µs | SQLite |
| Ten-row index range (EMDA `CheckpointStore`) | 46–61 µs | 12.9–13.1 µs | 18–20 µs | SQLite |
| Insert with one index (EMDA `CheckpointStore`) | 3.88–3.94 ms | 3.83–3.94 ms | 2.78–3.12 ms | PostgreSQL |
| Insert with three indexes (EMDA `CheckpointStore`) | 4.00–4.01 ms | 3.83–3.98 ms | 2.07–3.97 ms | PostgreSQL |
| `COUNT(*)` | 33–134 µs | 2.3–4.2 µs | 228–372 µs | SQLite; EMDA ahead of PostgreSQL |
| `SUM(...) WHERE` | 1.92–2.20 ms | 0.22–0.32 ms | 0.33–0.39 ms | SQLite |
| `GROUP BY` over 100 groups | 2.16–2.37 ms | 1.02–1.53 ms | 0.72–0.81 ms | PostgreSQL |
| Point join | 10–21 µs | 2.0–3.3 µs | 14–15 µs | SQLite |
| One-to-many join | 14–28 µs | 2.7–4.4 µs | 11–24 µs | SQLite |
| Join of one team's users, ordered | 94–149 µs | 16–27 µs | 32–42 µs | SQLite |
| Three-table join with `LIMIT` | 94–281 µs | 13–21 µs | 35–36 µs | SQLite |

EMDA beat PostgreSQL on `COUNT(*)` in every sample and on the point join in
one of two `Store` runs, and was slower than both engines on every other
workload. The indexed rows ran on EMDA's `CheckpointStore` only.
[Report, workload differences and raw results](../benchmarks/results/2026-11-28-sql-sqlite-postgresql/README.md)

### Historical: SQL against SQLite at `12e6de8f`

Paired run at `12e6de8f` on macOS (Apple M6, APFS). Both engines sync every
acknowledged write (SQLite WAL with `synchronous=FULL` and `fullfsync`).
p50 ranges over two runs and both EMDA backends. The SQL fixture has
10,000 rows; the join fixture 2,000 users.

| Operation | EMDA | SQLite | EMDA / SQLite |
| :-- | --: | --: | --: |
| Parse a statement | 7.1–7.8 µs | 11.8–13.5 µs | 0.5–0.7 |
| Primary-key SELECT | 23–24 µs | 13 µs | 1.8–1.9 |
| One-row INSERT | 3.93–3.94 ms | 3.07–3.89 ms | 1.0–1.3 |
| One-row UPDATE | 3.97–3.98 ms | 3.10–3.92 ms | 1.0–1.3 |
| One-row DELETE | 3.96–3.98 ms | 3.11–3.14 ms | 1.3 |
| Ten point UPDATEs in one transaction | 3.97–3.98 ms | 3.08–3.98 ms | 1.0–1.3 |
| Predicate scan of 10,000 rows | 2.83–3.13 ms | 0.97–1.17 ms | 2.4–3.2 |
| Indexed equality (`CheckpointStore`) | 34–37 µs | 15 µs | 2.2–2.5 |
| Ten-row index range (`CheckpointStore`) | 55–59 µs | 13 µs | 4.1–4.6 |
| Insert with one index (`CheckpointStore`) | 2.88–2.96 ms | 3.06–3.90 ms | 0.7–1.0 |
| Insert with three indexes (`CheckpointStore`) | 2.98–3.97 ms | 3.03–3.08 ms | 1.0–1.3 |
| `COUNT(*)` | 36–143 µs | 4.0–5.1 µs | 7–36 |
| `SUM(...) WHERE` | 1.91–2.25 ms | 0.37–0.38 ms | 5.0–6.2 |
| `GROUP BY` over 100 groups | 2.10–2.36 ms | 1.85–1.87 ms | 1.1–1.3 |
| Point join | 11–21 µs | 4.5–5.5 µs | 2.0–4.6 |
| One-to-many join | 12–28 µs | 5.9–7.3 µs | 1.7–4.7 |
| Join of one team's users, ordered | 110–156 µs | 38–44 µs | 2.5–4.1 |
| Three-table join with `LIMIT` | 106–281 µs | 29–35 µs | 3.1–9.6 |

EMDA parsed faster and won the one-index insert; durable writes were within
about 1.3×. Every read was slower, from about 1.1× (`GROUP BY`) to 36×
(`COUNT(*)` on `CheckpointStore`). The indexed rows ran on `CheckpointStore`
only, because with three indexes the table exceeds the 16,384-key snapshot
limit of the ordinary `Store`.
[Report and raw results](../benchmarks/results/2026-11-27-sql-vs-sqlite-12e6de8f/README.md)

### SQL baseline at `b739f6dc`

The same harness earlier the same day, before the count, scan, index and
join work. Kept as the reference for those changes.

| Operation | EMDA | SQLite |
| :-- | --: | --: |
| Parse a statement | 6–7 µs | 9–13 µs |
| Primary-key SELECT | 26–28 µs | 13 µs |
| Single-row INSERT, UPDATE or DELETE | 3.9–4.0 ms | 2.8–3.9 ms |
| Ten point UPDATEs in one transaction | 1.5–4.0 ms | 1.1–3.1 ms |
| Predicate scan | 4.1–4.3 ms | 0.7–0.8 ms |
| Indexed equality (CheckpointStore) | 23–42 µs | 14–16 µs |
| Ten-row index range (CheckpointStore) | 47–62 µs | 12–14 µs |
| Insert with one or three indexes (CheckpointStore) | 1.1–4.0 ms | 2.1–3.9 ms |
| `COUNT(*)` | 3.1–3.3 ms | 4–6 µs |
| `SUM(...) WHERE` | 3.3–3.4 ms | 0.38–0.46 ms |
| `GROUP BY` over 100 groups | 3.6–3.7 ms | 1.9–2.1 ms |
| Point join | 12–29 µs | 2–5.5 µs |
| One-to-many join | 18–42 µs | 2.7–7.1 µs |
| Ordered join of one team's users | 350–460 µs | 16–44 µs |
| Three-table join with `LIMIT` | 370–420 µs | 11–35 µs |

[Report and raw results](../benchmarks/results/2026-11-27-sql-vs-sqlite/README.md)

## Byte-key operations across ten engines

Historical Linux VM baseline, November 3, EMDA 0.1.0. Values are median
operations per second. The first column uses one client. The other workload
columns use four. Values are 64 bytes unless noted.

| Engine | Mixed · 1 client | Mixed · 4 clients | Reads only | Writes only | Mixed · 4 KiB | CRUD cycle |
| :-- | --: | --: | --: | --: | --: | --: |
| EMDA 0.1.0 | 4,862 | 10,397 | 30,000 | 5,825 | 5,709 | 7,547 |
| SQLite 3.49.1 (Rust) | 3,701 | 4,514 | 28,963 | 3,148 | 3,869 | 3,478 |
| SQLite 3.53.1 (Python) | 4,046 | 4,694 | 17,011 | 3,060 | 3,075 | 3,298 |
| PostgreSQL 18.6 | 3,710 | 6,868 | 13,745 | 5,074 | 4,218 | 4,591 |
| Redis 8.2.11 | 3,103 | 6,280 | 16,408 | 5,438 | 3,203 | 3,507 |
| MongoDB 8.0.34 | 1,607 | 3,786 | 5,798 | 3,046 | 2,944 | 2,579 |
| Turso / pyturso 0.8.3 | 2,933 | 1,929 | 8,215 | 1,405 | 1,404 | 1,247 |
| RocksDB 9.8.4 | 4,698 | 4,482 | 26,513 | 2,721 | 3,241 | 2,987 |
| LMDB 0.9.36 | 3,847 | 4,339 | 27,993 | 2,337 | 4,020 | 3,127 |
| DuckDB 2.0.0 | 595 | 1,249 | 2,942 | 833 | 1,172 | 929 |
| FoundationDB 7.3.79 | 767 | 2,494 | 5,797 | 2,019 | 2,195 | 1,887 |

The harness mixes in-process adapters and loopback services, and durability
settings are engine-specific, so the adapters are not matched; the report
lists each adapter's settings, read and write p50/p99, and run-to-run
variation.
[Full byte-key matrix](LOCAL_COMPARISON_2026_11_03.md)

## JSON document operations

Historical single-client Linux VM baseline, November 4–5. Values are p50
microseconds. CRUD used a small hot dataset. The compound range query is
from a separate run over 1,000 documents with ten matches.

| Operation | EMDA | SQLite | PostgreSQL | MongoDB |
| :-- | --: | --: | --: | --: |
| Create | 262 | 228 | 526 | 874 |
| Read by ID | 5.64 | 3.29 | 233 | 479 |
| Replace | 259 | 230 | 581 | 917 |
| Unique index lookup | 8.24 | 3.45 | 243 | 583 |
| Delete | 264 | 227 | 533 | 913 |
| Compound index range | 23.56 | 14.09 | 184.81 | 578.75 |

EMDA and SQLite ran in-process. PostgreSQL and MongoDB figures include
Python driver and loopback overhead, so those columns are not matched with
the in-process ones.
[Document CRUD](DOCUMENT_COMPARISON_2026_11_04.md) ·
[Compound range](COMPOUND_RANGE_CURRENT_2026_11_05.md)

## Serializable transactions

Eight clients ran durable, serializable two-key transactions on disjoint
keys on macOS, through EMDA's ordinary store transaction API.

| Engine | Transactions/s | p99 latency |
| :-- | --: | --: |
| EMDA ordinary store, read-set validation | 642–1,114 | 14.1–35.4 ms |
| SQLite | 261–487 | 5.8–14.9 ms |
| PostgreSQL 17 | 1,254–2,766 | 7.7–10.1 ms |

EMDA led SQLite on throughput here. PostgreSQL led on throughput, and both
engines had lower median latency with one client. Shared-key workloads
showed more retries and much higher tail latency in EMDA and PostgreSQL.
[Transaction benchmark and raw results](../benchmarks/results/2026-11-26-transaction-engine-comparison/README.md)

## Recovery and resources

- **Clean reopen, 262,144 initial keys.** On macOS, EMDA's ordinary store
  reached the first read in a median 80.88 ms at 33.70 MiB peak process RSS.
  Retained storage took 50.27 ms at 2.92 MiB. SQLite took 1.20 ms at 3.17 MiB.
  The report includes Linux, full-scan and write results.
  [Recovery comparison](../benchmarks/results/2026-11-22-recovery-sqlite-matrix/README.md)
- **Retained storage, 1,048,576 keys.** A warm-cache macOS reference workload
  used 9.7–11.5 MB peak worker RSS and a fresh process reached the first read
  after cleanup in 103–132 ms. Some write stalls exceeded one second.
  [Reference workload and raw results](../benchmarks/results/2026-11-26-reference-deployment-r1/README.md)

## Durability evidence

- **Physical power cut.** One Raspberry Pi 5 run on Samsung NVMe with ext4
  recovered all 497 acknowledged atomic batches (994 values) after power
  returned. [Power-cut test](../benchmarks/results/2026-11-26-physical-power-cut/README.md)
- **Off-host restore.** An ordinary-store backup created on macOS restored
  and verified all 99 expected records on a separate Linux host.
  [Restore test](../benchmarks/results/2026-11-26-offhost-store-backup-restore/README.md)

## Durable KV against version-pinned engines

The short mixed fixture on Pi 5 NVMe writes one distinct key and reads
it back immediately, 1,000 times per client. EMDA, SQLite 3.54.1 and
LMDB 1.0.2 ran embedded. Redis 8.12.0 used loopback TCP with AOF and
`appendfsync=always`. The preallocated EMDA candidate waited for both
independent file syncs. SQLite used WAL/FULL and LMDB synchronized
data and metadata.

The November 30 release check confirmed the version pins against
[SQLite's current release](https://sqlite.org/releaselog/current.html),
[Redis's GA release](https://github.com/redis/redis/releases/tag/8.12.0),
and the [LMDB change log](https://github.com/openldap/openldap/blob/master/libraries/liblmdb/CHANGES).

The [packed-index Pi matrix](../benchmarks/results/2026-11-30-kv-packed-current/README.md#pinned-single-key-comparison-on-pi-5)
verified 700,000 exact pairs across 105 cases. Packed EMDA led
every paired completion and every single-client write median.
SQLite led the paired write median by 7.08 µs at three clients
and 84.91 µs at sixteen. The
[RyzenServer repeat](../benchmarks/results/2026-11-30-kv-packed-ryzen-point/README.md)
also found faster completion and the same two open median targets.

The [current Pi 5 single-key repeat](../benchmarks/results/2026-11-30-kv-current-refresh-mixed/README.md)
verified 700,000 exact pairs across 105 successful cases and records
three SQLite lock timeouts at sixteen clients. EMDA led all paired
completion times and single-client write medians. SQLite led the
paired write median by 22.60 µs at three clients and 88.72 µs at
sixteen. At sixteen clients EMDA had 6.78 MiB peak RSS versus
SQLite's 9.59 MiB.

The [16,384,000-key batch comparison](../benchmarks/results/2026-11-30-kv-packed-ryzen-16m/README.md)
verified 245,760,000 exact pairs. Packed EMDA reached 1,122,501 keys/s
with 1,301 MiB peak RSS and led every paired completion and batch
p99. SQLite led every paired batch median.

The [32,768,000-key RyzenServer match](../benchmarks/results/2026-11-30-kv-ryzen-32m/README.md)
verified 393,216,000 exact pairs. Current EMDA reached 820,018 keys/s
and 2,531.40 MiB peak RSS. It led every paired completion and batch
write p99. SQLite led the batch median and had the lowest peak RSS.
Redis's initial container hit its 2 GiB limit. The three successful
Redis cases used 8 GiB with the same AOF settings and CPU allocation.

The [4,096,000-key Pi 5 repeat](../benchmarks/results/2026-11-30-kv-current-refresh-scale/README.md)
verified 61,440,000 exact pairs. The current build reached 779,350 keys/s
with 394.92 MiB peak RSS. It led every paired completion and batch write
p99 against SQLite, LMDB, and Redis TCP. SQLite led each batch median.

Private Pi loop-image trials with
[strict F2FS](../benchmarks/results/2026-11-30-kv-f2fs-strict/README.md),
[XFS](../benchmarks/results/2026-11-30-kv-xfs/README.md), and
[ext4 writeback](../benchmarks/results/2026-11-30-kv-ext4-writeback/README.md)
kept both independent file syncs and measured filesystem sensitivity.
The native results remain the basis for both median targets.

The [persistent authenticated TLS service matrix](../benchmarks/results/2026-11-30-kv-tls-session/README.md)
verified 180,000 exact pairs after restart. At sixteen clients, EMDA
sessions reached 4,344 keys/s, persistent Redis TLS reached 2,546,
and single-request EMDA reached 517. EMDA sessions led all paired
completion times. Redis led write p50 and p99 at three clients.
The [earlier matrix](../benchmarks/results/2026-11-30-kv-tls-services-fixed/README.md)
also measured Redis reconnecting for every request.

The [direct point-record TLS repeat](../benchmarks/results/2026-11-30-kv-tls-point-record/README.md)
saved 26 log bytes per write and verified 180,000 exact pairs after
restart. At sixteen clients it lowered paired write p50 and p99 by
0.341 and 1.020 ms against the batch-record EMDA server. The paired
write median rose at one and three clients.

The durable KV benchmark accepts up to 40 million keys per case.
On a host with sufficient free memory, pass `--redis-memory-mib 8192`
to set an 8 GiB Redis container limit. The matrix records the setting
and verifies what Docker applied. A resume can change that limit while
its verified prefix contains only embedded runs. Once a Redis run
succeeds, the limit is part of the matched settings for every resume.

### Earlier baseline

| Original target | EMDA at `09363e10` | Closest competitor | Paired rounds led |
| --- | ---: | ---: | ---: |
| One-client write p50 | 0.478 ms | LMDB 1.000 ms | 5/5 |
| One-client completion | 0.486 s | SQLite 1.013 s | 5/5 |
| Three-client write p50 | 0.492 ms | SQLite 0.494 ms | 3/5 |
| Sixteen-client write p50 | 0.578 ms | SQLite 0.468 ms | 0/5 |

EMDA completed all paired workloads ahead of the three competitors.
SQLite retained all sixteen-client write medians. At three clients
EMDA led three paired medians and SQLite led two. The 75 completed
cases verified 500,000 exact pairs after reopen or Redis restart.
The [baseline matrix](../benchmarks/results/2026-11-30-kv-published-batch-matched/README.md)
includes the recovery of the 66-case prefix after a SQLite lock timeout.
The [earlier queue-policy confirmation](../benchmarks/results/2026-11-30-kv-pi-matched-confirmation/README.md)
covers the preceding policy and its tail latency trade-offs.

The larger mixed workload exercised 262,144 keys with sixteen
clients. The EMDA control completed in 26.119 s at 10,037 keys/s.
Redis TCP was the next to finish at 310.659 s. SQLite kept the
lowest write median and used 17.37 MiB peak RSS versus 73.46 MiB for
EMDA. This matrix verified 3,112,960 exact pairs across all cases.
[Mixed scale comparison](../benchmarks/results/2026-11-30-kv-mixed-scale-16384/README.md)

The [earlier native Pi batch matrix](../benchmarks/results/2026-11-30-kv-published-batch-scale/README.md)
verified 61,440,000 pairs at 4,096,000 keys per case. The
published EMDA build reached 668,235 keys/s and led every
paired competitor completion and batch p99. SQLite retained
the lowest batch median and peak RSS. EMDA reached 678 MiB
peak RSS, higher than its control in each round.

In the earlier Pi batch fixture, sixteen clients wrote 4,096,000 keys
in atomic groups of 1,000. EMDA control led at 651,925 keys/s and
660.81 MiB peak RSS. SQLite reached 325,516 keys/s and 17.52 MiB,
and had the lowest per-batch median. The 40 scale cases verified
60,800,000 pairs. The compact and boxed index experiments are tracked
in the adjacent default and preallocated Store reports.
[Batch scale comparison](../benchmarks/results/2026-11-29-kv-batch-scale/README.md) ·
[Default Store indexes](../benchmarks/results/2026-11-30-kv-default-store-index/README.md) ·
[Pi compact indexes](../benchmarks/results/2026-11-30-kv-pi-compact-scale/README.md)

The [Atlas inline-index comparison](../benchmarks/results/2026-11-30-kv-inline-index-atlas/README.md)
measured both Store paths at 4,096,000 keys. Storing short keys
inside the index lowered preallocated peak RSS from 617.01 to
350.32 MiB and cut the sixteen-client mixed median in every paired
round. Default Store three-client mixed p99 rose from 1.895 to
2.904 ms. In the separate [Atlas matched competitor repeat](../benchmarks/results/2026-11-30-kv-inline-matched-atlas/README.md),
the same inline build retained the single-client wins and lower
memory. SQLite led the three- and sixteen-client write medians
in every paired round.
A [matched Atlas scale-up](../benchmarks/results/2026-11-30-kv-independent-atlas-scale/README.md)
verified 184,320,000 pairs across all engines. At 8,192,000 keys
the compact candidate reached 571,965 keys/s and 663 MiB peak
RSS. The EMDA control reached 591,772 keys/s and 1,374 MiB.
SQLite retained the lowest batch median and peak RSS.

A [batch preparation trial](../benchmarks/results/2026-11-30-kv-encoded-batch-locations/README.md)
reused the local encoder's child locations. At 4,096,000 keys
it lowered batch p50 from 28.56 to 26.01 ms against the
same-binary decoder and verified 61,725,000 pairs across the
full matrix. The earlier compact build kept a slightly shorter
median wall window. The [Pi repeat](../benchmarks/results/2026-11-30-kv-encoded-batch-locations-pi/README.md)
lowered the batch median from 24.90 to 24.49 ms, with a higher
p99. It verified 61,725,000 pairs across all cases.
The [current-engine Aydin repeat](../benchmarks/results/2026-11-30-kv-batch-engine-aydinsvr/README.md)
verified 20,670,000 pairs. At 2,048,000 keys it reduced
peak RSS and pooled p99 while keeping a similar write window.
It did not lead the paired batch medians consistently.
A [native Pi comparison](../benchmarks/results/2026-11-30-kv-batch-engine-pi/README.md)
with that same patch reduced all five paired batch medians and
completion windows. It verified 20,670,000 exact reopened pairs.

On [Atlas, a packed 16-byte key variant](../benchmarks/results/2026-11-30-kv-packed-index-atlas/README.md)
lowered 4,096,000-key batch peak memory again. It slowed completion
relative to both controls. Alternating the old and new binaries
on the same stores verified 73,728 exact reopened pairs.

The [Pi inline queue confirmation](../benchmarks/results/2026-11-30-kv-pi-inline-queue-matched/README.md)
verified another 500,000 exact pairs. Its three-client pooled
write median was within 0.3 µs of SQLite, with three of five
paired wins. SQLite led the sixteen-client write median in
all five rounds. The candidate's three-client write p99
increased against the EMDA control in this rotation.
In an [eleven-round three-client repeat](../benchmarks/results/2026-11-30-kv-pi-queue-three-client-repeat/README.md),
EMDA led the pooled median and completed every round first.
SQLite led the write median in ten of eleven paired rounds.

The [sync timing diagnostic](../benchmarks/results/2026-11-30-kv-pi-sync-cost/README.md)
gauges the storage interval separately from request time. The
[synchronized-write trials](../benchmarks/results/2026-11-30-kv-paired-dsync/README.md)
record how the same syscall variants behaved on virtio and NVMe.
The [sync ownership trial](../benchmarks/results/2026-11-30-kv-sync-role-order/README.md)
tested both acknowledgement gates and measured a higher sixteen-client
p99 with the boundary on the worker. The
[request-aligned trace](../benchmarks/results/2026-11-30-kv-request-phase-trace/README.md)
joins 95,000 individual writes with their queue, synchronization and
publication costs.

The [completed-batch cleanup trial](../benchmarks/results/2026-11-30-kv-completion-cleanup/README.md)
reopened 16,060,000 exact pairs on Pi NVMe. Moving buffer destruction
outside the coordinator lock lowered the sixteen-client write p50 and
increased the read p95. In a [fifteen-round matched repeat](../benchmarks/results/2026-11-30-kv-completion-cleanup-matched/README.md),
SQLite retained the three-client p50 lead in fourteen rounds. EMDA
led completion and write p99 in every round. Both changes remain
experimental.

The [one-inode boundary prototype](../benchmarks/results/2026-11-30-kv-one-inode/README.md)
uses one data sync for two ranges in the preallocated file. Pi NVMe
verified 492,000 exact pairs in the matched comparison. The three-client
write median was within 1 µs of SQLite, with eight wins in fifteen
paired rounds. SQLite led all seven sixteen-client medians. The report
includes failure injection and software replay before and after the
sync. Physical qualification for this layout is open.

The [single-file rollback comparison](../benchmarks/results/2026-11-30-kv-single-inode-rollback/README.md)
showed that the inline boundary can roll back with the records.
The independently witnessed opener rejected that same records-file
rollback. This disqualifies the inline layout as a replacement
for the two-file preallocated mode.

The [paired io_uring checks](../benchmarks/results/2026-11-30-kv-independent-uring/README.md)
kept the two independent file syncs but ran slower than the
worker-thread control. With the independent boundary, an
[Atlas pending-map trial](../benchmarks/results/2026-11-30-kv-flat-pending-atlas/README.md)
lowered the three-client write p99 in all seven paired rounds
against both EMDA controls. SQLite retained both concurrent
write-median leads in that rotation.

The [independently witnessed Pi repeat](../benchmarks/results/2026-11-30-kv-protected-flat-pending-pi/README.md)
verified 532,000 pairs and did not reproduce that three-client
tail improvement. SQLite led both concurrent write medians in
all seven paired rounds.

A [queue-backed pending-key trial](../benchmarks/results/2026-11-30-kv-protected-pending-view/README.md)
lowered sixteen-client read p95 from 17.20 to 3.70 µs and raised
write p99 from 669.91 to 777.52 µs against its same-binary tree.
All 532,000 reopened pairs matched. SQLite led both write medians
in all seven paired rounds.

A [commit-buffer reuse trial](../benchmarks/results/2026-11-30-kv-protected-group-reuse/README.md)
verified another 532,000 pairs and recorded whole-device NVMe counters.
At sixteen clients the candidate completed a median 2,011 physical
flushes against SQLite's 16,092 and finished every paired workload
first. SQLite kept all seven sixteen-client medians and six of seven
three-client medians. Reuse did not consistently beat the EMDA tree.

A [reanalysis of two Pi matrices](../benchmarks/results/2026-11-30-kv-pi-tail-concentration/README.md)
found that the slowest one percent of sixteen-client writes
accounted for about 90% of summed SQLite write time and
2.27% to 3.22% of EMDA write time. SQLite led concurrent
write p50 while EMDA completed the workload earlier.

A [native NVMe trace](../benchmarks/results/2026-11-30-kv-pi-flush-timeline/README.md)
found two device flush issues and completions inside each of the
6,017 matched EMDA sync groups. The sixteen-client sync group
median was 473 µs. The last completion preceded the end of the
two-call interval by a median 4 µs.

A [filesystem-scoped sync diagnostic](../benchmarks/results/2026-11-30-kv-isolated-syncfs/README.md)
kept both independent files on a disposable ext4 VM volume.
It lowered ordered-mode p50 and increased both p99 and completion time.
It leaves the file-specific sync path unchanged.

An [engine-level Pi repeat](../benchmarks/results/2026-11-30-kv-native-separate-files-syncfs/README.md)
used a private NVMe-backed loop mount with independent files.
The filesystem barrier raised the sixteen-client pooled write p50
from 590 to 1,100 µs and lost all paired completion windows against
parallel file sync. All 285,000 reopened pairs matched.

A [native Pi writeback probe](../benchmarks/results/2026-11-30-kv-pi-predrain/README.md)
used both independent file syncs. Asynchronous hints lowered
the paired sixteen-record median by 9.94 µs and raised pooled
p99. Waiting for earlier writeback raised the paired median.
The probe verified 136,800 records and 36 final markers.

The [engine-level writeback repeat](../benchmarks/results/2026-11-30-kv-paired-writeback-engine/README.md)
verified another 532,000 pairs. At sixteen clients the candidate
raised pooled write p50 from 550 to 568 µs and p99 from 716 to
2,979 µs relative to the same binary with hints disabled.
The original paired sync path remains the reference.

An [Atlas file-placement probe](../benchmarks/results/2026-11-30-kv-page-contained-atlas/README.md)
kept both independent syncs and avoided groups spanning a 4 KiB
page. Pooled sixteen-record p50 fell from 496 to 467 µs while
the logical span grew by 14%. The probe verified 205,200 records
and 36 markers. The [Pi repeat](../benchmarks/results/2026-11-30-kv-page-contained-pi/README.md)
reduced paired sixteen-record p50 by 5.30 µs and increased
pooled p99. No database format change was made.

A [native Pi sync worker placement trial](../benchmarks/results/2026-11-30-kv-sync-worker-affinity-pi/README.md)
verified 665,000 pairs. Pinning the worker to CPU 1 lowered the
paired sixteen-client write median by 7.59 µs against the
interposed control. SQLite still led all seven medians.

A [Pi collection deadline trial](../benchmarks/results/2026-11-30-kv-low-group-deadline-pi/README.md)
verified 665,000 pairs. A 12 µs deadline for small commit groups cut
paired write p50 by 3.56 µs at three clients and 5.85 µs at sixteen
against the shipped setting. SQLite led all paired write medians.
The shorter deadline raised pooled three-client p99.

An [equal CPU-budget Pi comparison](../benchmarks/results/2026-11-30-kv-pi-core-budget/README.md)
verified 532,000 pairs. Four CPUs reduced the paired sixteen-client
EMDA write median by 23.50 µs compared with two CPUs. At four CPUs
SQLite's paired median lead was 84.78 µs.

A [direct-marker file trial](../benchmarks/results/2026-11-30-kv-direct-marker-atlas/README.md)
kept the log buffered. The aligned direct marker write raised
the paired sixteen-record median by 81.98 µs against an equal
sized buffered marker. All 190,000 records and 50 marker pages
verified exactly.

A [21-round repeat and scale trial](../benchmarks/results/2026-11-30-kv-one-inode-repeat-scale/README.md)
measured a 3.43 µs paired three-client median advantage over SQLite
and thirteen paired wins. At 4,096,000 batch keys the prototype ran
at 667,836 keys/s and reached 389.42 MiB peak RSS. SQLite ran at
324,006 keys/s and reached 13.89 MiB.

The [one-inode request trace](../benchmarks/results/2026-11-30-kv-one-inode-request-phases/README.md)
joined 224,000 requests to their phases. It measured a 450.5 µs
median sync interval and a 532.4 µs unprobed write median.
The paired SQLite median was 461.5 µs. A
[separate single-file probe](../benchmarks/results/2026-11-30-kv-single-flush-layouts/README.md)
found that batching a synthetic trailer with the record write
lowered storage latency. It did not establish the same recovery
checks as a separately verifiable boundary.

A [request-level gap analysis](../benchmarks/results/2026-11-30-kv-pi-gap-attribution/README.md)
held observed phases fixed. At sixteen clients the two-file
sync interval alone was 477 µs against a 461 µs median across
17 uninstrumented SQLite round medians. At three clients, removing
the observed queue and outside intervals brought the EMDA
arithmetic median within one microsecond of its reference.

An [Atlas witness comparison](../benchmarks/results/2026-11-30-kv-witness-canonical-cache-atlas/README.md)
read and compared the full expected marker instead of decoding it
on success. It verified 300,000 pairs without a consistent write
latency improvement. The engine retains its decoder path.

A [parallel-flush diagnostic](../benchmarks/results/2026-11-30-kv-flush-lanes/README.md)
split the same synthetic records across one, two or four
independently synchronized files on the Pi. The one-file case
had both the lowest median and the highest throughput.

A [collection-target screen](../benchmarks/results/2026-11-30-kv-inline-collection/README.md)
on the same one-inode path found that starting sooner worsened
sixteen-client write p99 and completion in every paired round
for all three caps. The regular collection policy stayed ahead
of the caps.

A [three-client short-wait trial](../benchmarks/results/2026-11-30-kv-inline-short-wait/README.md)
tested two, five and ten microseconds of bounded readiness
checking before the normal condition wait. It found higher
CPU usage and no clear advantage over the regular collector.

A [combined admission trial](../benchmarks/results/2026-11-30-kv-inline-admission/README.md)
removed one queue-lock transition for small writes. It reduced
pooled sixteen-client write p99 and won that metric in five of
nine paired rounds. It did not establish a write median advantage
against the inline control.

A [caller and publication timing trace](../benchmarks/results/2026-11-30-kv-one-inode-request-edges/README.md)
joined 224,000 writes to both ends of the public call. In full
groups of sixteen the last four admitted writes spent a median of
45.65 µs between publication and return. The first four spent 19.57 µs.
The combined admission mode retained this rank pattern.

An [Atlas collector handoff trial](../benchmarks/results/2026-11-30-kv-collector-handoff-atlas/README.md)
let the last small write lead a full group. It lowered the
paired write median by 25.81 µs at three clients and 15.67 µs
at sixteen. It verified 285,000 timed reopened pairs.
A [native Pi repeat](../benchmarks/results/2026-11-30-kv-collector-handoff-pi/README.md)
did not reproduce the median gains and lowered pooled
sixteen-client write p99. SQLite retained every paired write
median on both hosts.

A [grouped futex wake trial](../benchmarks/results/2026-11-30-kv-inline-cohort-wake/README.md)
confirmed a single call woke up to fifteen waiters and found
lower read p95. It produced a higher pooled write p99 and did
not consistently improve the paired write median.

A [small-allocation screen](../benchmarks/results/2026-11-30-kv-inline-small-allocations/README.md)
lowered the pooled sixteen-client write median by 11.83 µs with
both changes enabled. It produced less consistent three-client
performance and did not justify the wider queue entry layout.

The [one-inode gather and cleanup trial](../benchmarks/results/2026-11-30-kv-inline-gather-clear/README.md)
did not reproduce the earlier two-file latency gains. The combined
mode's sixteen-client pooled median and p99 rose against the inline
control while its median completion time decreased.

The [matched Atlas comparison](../benchmarks/results/2026-11-30-kv-one-inode-atlas/README.md)
verified another 500,000 exact pairs. The one-inode candidate
led all three competitors on single-client write p50 and completion
in every round. Against SQLite it won three of five three-client
write medians and none of five at sixteen. Embedded engines ran on
CPUs 0–1. The Redis server used CPUs 2–3 and local TCP.

An [Atlas affinity sweep](../benchmarks/results/2026-11-30-kv-inline-affinity-atlas/README.md)
found the same sixteen-client write-median gap on one, two and
four logical CPUs. It verified 672,000 additional exact pairs.

The [preallocated block replay](../benchmarks/results/2026-11-29-kv-preallocated-block-replay/README.md)
reopened exact records at the acknowledged cuts. A separate interrupted
parallel-sync cut persisted the boundary ahead of the next log record.
Open rejected that image even though the earlier acknowledged prefix
was intact. The ordered-barrier experiment reopened that cut and added
406 µs to the sixteen-client mixed write median.
[Ordered-barrier timings](../benchmarks/results/2026-11-29-kv-ordered-boundary-latency/README.md)

In the [ext4 data-journal trial](../benchmarks/results/2026-11-30-kv-ext4-data-journal/README.md),
software replay opened all held cuts under `data=journal`. The separate
nested-VM timing comparison measured a higher write median for both
embedded engines with the journal. Physical recovery under this
configuration remains unverified.

## Detailed benchmark reports

The [paired row-store benchmark](../benchmarks/results/2026-11-29-pgrust-row-store/README.md)
compares EMDA with PostgreSQL 19.0 and pgrust 0.4-beta and publishes raw samples.
The [durable write matrix](../benchmarks/results/2026-11-29-durable-sql-writes/README.md)
adds SQLite, single and three-client commits, 1,000-row atomic batches,
and embedded CPU and peak memory measurements.
The [TLS certificate benchmark](../benchmarks/results/2026-11-29-tls-certificate-cpu/README.md)
compares RSA-2048 and ECDSA P-256 for authenticated requests and durable SQL
writes over the same hybrid key exchange.
The [atomic-batch allocation comparison](../benchmarks/results/2026-11-29-batch-index-publication/README.md)
measures allocator requests, peak RSS and durable write latency.
The [capped server group-commit comparison](../benchmarks/results/2026-11-29-quota-group-commit/README.md)
covers separate one-row commits and repeated 64-row atomic inserts over hybrid TLS.
The [scaling comparison](../benchmarks/results/2026-11-29-capped-server-scaling/README.md)
extends those workloads through 16 clients and reports peak worker memory.
The [TLS handler comparison](../benchmarks/results/2026-11-29-tls-handler-reuse/README.md)
measures CPU and thread creation after enabling bounded handler reuse.
The [vectored TLS comparison](../benchmarks/results/2026-11-29-tls-vectored-writes/README.md)
measures socket calls and CPU after sending queued TLS records together.
The [TLS readiness comparison](../benchmarks/results/2026-11-29-tls-ready-io/README.md)
measures deadline-aware I/O that waits only when the socket would block.
The [TLS reply and close comparison](../benchmarks/results/2026-11-29-tls-reply-close/README.md)
measures socket writes, server CPU and peak memory when the reply and TLS close alert flush together.
The [document allocation comparison](../benchmarks/results/2026-11-29-document-key-allocation/README.md)
reports allocation, CPU, peak RSS and a Raspberry Pi comparison with SQLite WAL/FULL.
The [SQL integer decoding comparison](../benchmarks/results/2026-11-29-sql-integer-decoding/README.md)
measures warm analytical queries and process CPU and memory on macOS and Raspberry Pi.
The [cold log-cache comparison](../benchmarks/results/2026-11-29-sql-cold-log-cache/README.md)
measures NVMe reads and analytical latency with the same open store on Raspberry Pi.
The [shared aggregate column comparison](../benchmarks/results/2026-11-29-shared-aggregate-column/README.md)
measures repeated single-column SQL aggregates on macOS and Raspberry Pi.
The [cold PostgreSQL comparison](../benchmarks/results/2026-11-29-sql-cold-postgres/README.md)
compares four verified cold and warm analytical queries on the same Pi and NVMe filesystem.
The [cold SQLite comparison](../benchmarks/results/2026-11-29-sql-cold-sqlite/README.md)
measures the same queries in process and reports storage reads, CPU and peak RSS.
The [selective UTF-8 validation experiment](../benchmarks/results/2026-11-29-flat-utf8-scan/README.md)
reduced Pi analytical CPU and slowed three-client document throughput.
The [schema-guided SQL follow-up](../benchmarks/results/2026-11-29-schema-guided-utf8/README.md)
preserves generic document validation and reduces analytical CPU on both hosts.
The [integer SQL key comparison](../benchmarks/results/2026-11-29-integer-sql-key-encoding/README.md)
measures key encoding, analytical CPU, point reads, and durable writes against SQLite.
The [schema-guided join comparison](../benchmarks/results/2026-11-29-sql-join-layout/README.md)
measures join CPU and latency against SQLite and reports a separate macOS memory probe.
The [chunked hash join comparison](../benchmarks/results/2026-11-29-sql-hash-join-arena/README.md)
measures resident memory during repeated joins and verifies result and latency controls.
The [analytical SQL direct-slot comparison](../benchmarks/results/2026-11-29-sql-analytical-direct-slots/README.md)
measures scan and grouping improvements against SQLite and PostgreSQL.
The [SQL scan and filter follow-up](../benchmarks/results/2026-11-29-sql-scan-review/README.md)
measures cold and warm latency, CPU, and physical reads against SQLite.
The [SQLite scan anatomy and packed storage experiment](../benchmarks/results/2026-11-29-sql-packed-scan/README.md)
explains the physical read gap and records compact SQL and Store-level prototypes.
The [SQL transaction block experiment](../benchmarks/results/2026-11-29-sql-block-transactions/README.md)
measures verified packed scans, snapshot validation, and reuse across ordinary SQL transactions.
The [persistent SQL block experiment](../benchmarks/results/2026-11-29-sql-persistent-blocks/README.md)
measures a verified file and log-suffix merge after reopening the ordinary store.
The [automatic block refresh experiment](../benchmarks/results/2026-11-29-sql-persistent-refresh/README.md)
measures an incremental query refresh immediately after each durable two-row commit.
The [packed SQL rollover experiment](../benchmarks/results/2026-11-29-sql-block-rollover/README.md)
measures steady-state latency and the cost of rebuilding when the overlay fills.
The [managed SQL block experiment](../benchmarks/results/2026-11-29-sql-managed-blocks/README.md)
verifies authenticated replacement, restart, and disk-full behavior after a rebuild.
The [embedded packed SQL comparison](../benchmarks/results/2026-11-29-sql-packed-api/README.md)
measures the opt-in API against SQLite on warm macOS and cold and warm Raspberry Pi NVMe.
The [durable update and packed rollover comparison](../benchmarks/results/2026-11-29-sql-packed-mixed/README.md)
measures verified update-and-filter pairs and the cost of publishing a new projection.
The [four-reader packed comparison](../benchmarks/results/2026-11-29-sql-packed-concurrent/README.md)
measures shared refresh latency after durable batches and verifies concurrent snapshot behavior.
The [overlapping writer and reader comparison](../benchmarks/results/2026-11-29-sql-packed-overlap/README.md)
measures successful reads, transaction conflicts, and durable writes against SQLite.
The [hybrid TLS SQL plan comparison](../benchmarks/results/2026-11-29-tls-sql-plan-cache/README.md)
measures repeated authorized queries, their server CPU cost, and a syntax-miss control.
The [authenticated packed TLS comparison](../benchmarks/results/2026-11-29-tls-packed-sql/README.md)
measures the server opt-in for verified projections and checks fallback after writes.
The [timed packed refresh comparison](../benchmarks/results/2026-11-29-tls-packed-refresh/README.md)
measures post-write reads with verified updates applied in memory.
The [background packed rollover comparison](../benchmarks/results/2026-11-29-tls-packed-rollover/README.md)
measures recovery of packed reads after the overlay reaches its limit.
The [packed worker wakeup comparison](../benchmarks/results/2026-11-29-tls-packed-wakeup/README.md)
measures the publication phases and how promptly background rebuilds begin.
The [Linux rollover contention comparison](../benchmarks/results/2026-11-29-tls-packed-contention/README.md)
measures publication and request tails with two simultaneous writers.
The [witnessed-range comparison](../benchmarks/results/2026-11-29-tls-packed-witness-boundary/README.md)
measures write contention after moving packed log inspection outside the writer barrier.
The [packed snapshot comparison](../benchmarks/results/2026-11-29-tls-packed-snapshot/README.md)
measures publication while writes are still committing.
The [packed overlay comparison](../benchmarks/results/2026-11-29-tls-packed-overlay/README.md)
measures batched refresh and row sharing during concurrent writes.
The [packed rollover interruption drill](../benchmarks/results/2026-11-29-tls-packed-crash/README.md)
checks acknowledged writes and artifact recovery on either side of file replacement.
The [sixteen-client SQL range check](../benchmarks/results/2026-11-29-sql-range-admission/README.md)
verifies disjoint writes and complete reads during packed rollover.
The [v0.3.1 Raspberry Pi verification](../benchmarks/results/2026-11-29-v031-pi-mixed/README.md)
compares durable embedded writes and filters against SQLite on NVMe.
The [Pi packed recovery rehearsal](../benchmarks/results/2026-11-29-packed-power-rehearsal/README.md)
checks recovery and off-host evidence on either side of packed file replacement.
The [v0.3.1 document and KV comparison](../benchmarks/results/2026-11-29-v031-documents-and-kv/README.md)
compares durable workloads against five other engines with up to 16 clients.
The [packed column comparison](../benchmarks/results/2026-11-29-packed-column-reads/README.md)
measures selective aggregates and full-column controls on macOS and Pi.
The [join group-key comparison](../benchmarks/results/2026-11-29-join-group-key-reuse/README.md)
measures grouping after joins on both storage backends on macOS and Raspberry Pi.
The [streamed aggregate join comparison](../benchmarks/results/2026-11-29-streamed-aggregate-joins/README.md)
measures latency and peak process memory when grouping consumes rows directly.
The [durable KV scaling comparison](../benchmarks/results/2026-11-29-durable-kv-sixteen-clients/README.md)
compares EMDA-DB, SQLite, LMDB and Redis on Raspberry Pi through 16 clients.
The [mixed KV benchmark](../benchmarks/results/2026-11-29-mixed-durable-kv/README.md)
adds a checked read after each durable write and reports read latency separately.
The [request CPU comparison](../benchmarks/results/2026-11-29-project-request-cpu/README.md)
measures the cost of opt-in per-project request CPU counters in a shared worker.
The [read-heavy document matrix](../benchmarks/results/2026-11-29-read-heavy-document-matrix/README.md)
compares indexed reads and durable replacements through 16 clients across
EMDA, SQLite, MongoDB and PostgreSQL, including CPU and peak RSS.
The [replication fanout comparison](../benchmarks/results/2026-11-29-replication-fanout/README.md)
measures source writes, CPU, peak RSS and durable catch-up with up to two remote follower hosts.
It also measures how page capacity, log growth, SSH reuse and follower pacing affect catch-up.
Paired tests measure the optimized page apply on the Pi and through the two-follower replication pipeline.
The [Python TCP comparison](../benchmarks/results/2026-11-29-python-tcp-nodelay/README.md)
measures short status requests and durable SQL commits before and after disabling Nagle's algorithm.
The [Python partition read comparison](../benchmarks/results/2026-11-29-python-partition-fanout/README.md)
measures ordered SQL reads across two and three remote workers, including
throughput, CPU and RAM with up to twelve concurrent callers.

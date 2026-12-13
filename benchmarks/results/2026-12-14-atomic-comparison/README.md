# Atomic groups of 16 new keys on Linux

At 64 bytes per value, economy delivered 10,811 keys/s, about 7% below
Redis and 24% below PostgreSQL by median. At 4 KiB, ordinary delivered
6,273 keys/s, about 27% below Redis and 19% below PostgreSQL.
SQLite led at 4 KiB with the highest median request p99. Both EMDA
profiles used less total trial CPU than the other network deployments,
including the final individual reads. A write-only CPU comparison needs
separate sampling around the timed loop.

All 50 trials verified 102,400 timed inserts plus 800 warmup inserts.
[Raw records](trials.tar.gz) SHA-256
`680848be48ae4be9762b7e2f0e11f857fdec10433aa56e2e8d87625ad8aec848`.
Each table entry is the median of five trials except the throughput range.

| Bytes | Deployment | Keys/s | Range | p50 µs | p99 µs | Total CPU ms |
|---:|---|---:|---:|---:|---:|---:|
| 64 | sqlite | 13,247 | 11,487–15,094 | 1,177 | 2,296 | 113.5 |
| 64 | ordinary | 10,654 | 7,557–10,688 | 1,451 | 2,987 | 574.0 |
| 64 | postgres | 14,196 | 12,526–17,002 | 1,081 | 1,685 | 1167.5 |
| 64 | economy | 10,811 | 8,606–11,886 | 1,395 | 2,663 | 541.6 |
| 64 | redis | 11,607 | 10,250–14,909 | 1,299 | 2,355 | 857.7 |
| 4096 | sqlite | 15,412 | 13,132–17,907 | 671 | 8,012 | 194.2 |
| 4096 | ordinary | 6,273 | 5,839–7,089 | 2,461 | 4,442 | 760.5 |
| 4096 | postgres | 7,739 | 6,678–8,535 | 1,771 | 3,459 | 1348.4 |
| 4096 | economy | 6,114 | 5,575–7,376 | 2,441 | 4,802 | 723.0 |
| 4096 | redis | 8,591 | 7,455–9,776 | 1,755 | 4,610 | 934.2 |

EMDA server SHA-256 `5619a0d5a4650e3b3fd9fdd4ce9cf082dfe5253a1df307548528a507b80057f9`.

## What was measured

One persistent Python 3.15 client supplied 16 distinct new keys at a time.
Each fresh deployment received one untimed warmup commit followed by 128
timed commits (2,048 keys). Values came from SHAKE-256 and key bytes
included the same trial prefix across deployments. A new connection read
all 2,064 keys and checked each byte after the timed phase. SQLite also
reopened its file and checked integrity. The servers remained online.
No crash, rollback, or power-loss equivalence can be inferred here.

| Deployment | Write and persistence policy | Connection |
|---|---|---|
| EMDA ordinary / economy | kv_put_many with durable acknowledgement | TLS 1.3 X25519MLKEM768 loopback |
| PostgreSQL 18.7 | One multi-row upsert in autocommit, fsync and synchronous_commit on | Loopback TCP |
| Redis 8.12.0 | MSET, AOF always | Loopback TCP |
| SQLite 3.46.1 | One multi-row upsert in autocommit, WAL FULL | Embedded |

The standalone MongoDB topology in this lab cannot offer one atomic
commit across sixteen independent documents. Its single-key comparisons
remain in the [mixed workload](../2026-12-13-pinned-kv/).

Each deployment occupied every launch position once per size. The
rotations preserve cyclic neighbor order. Trial medians and min–max rates
describe this shared host. Only 128 observations feed each request
percentile, so the nearest-rank p99 is the second slowest request.
Client encoding and network time count. Forming batches, service
startup and verification are outside the latency and rate timers.

CPU sums client and server cgroup usage deltas, including connection,
configuration checks and all verification reads. The server interval also
covers driver launch. These costs cannot isolate CPU per write. Server
and client each had 2 CPUs and 512 MiB with no additional swap.
Embedded SQLite shared a 4-CPU, 1 GiB allowance with its driver.
Raw snapshots include cgroup memory peaks (including startup and file
cache) and I/O counters. The backing host uses ext4 on /dev/vda4,
Linux 6.12.118+deb13-amd64. Docker layers, volumes and bind mounts
can have different write costs. The deployment comparisons include
those differences and the different transports.

## Reproduction

Use a fresh disposable export of `8f72d44e` on Linux x86-64 with
the pinned Docker images cached. Copy build.sh, drivers.sh and trials.sh
from here to its root. Run `mkdir drivers && sh drivers.sh && sh build.sh &&
sh trials.sh`. The measured server was built at `8b657ad6` with identical
Rust sources and SDK. The new lab scripts were copied separately and
checked against [these hashes](sources.sha256).

Extract trials.tar.gz in a fresh directory, copy review.py there and run
`sha256sum -c trial.sha256 && python3 review.py`. The verifier checks
all 50 records, order, generated workload digests, readback counts, OOM
counters, binary consistency and timings.

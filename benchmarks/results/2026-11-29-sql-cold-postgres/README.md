# Cold analytical reads in EMDA-DB and PostgreSQL on Raspberry Pi

EMDA-DB `bd484095` and PostgreSQL 19.0 ran on one Raspberry Pi 5,
Linux 6.12 and NVMe ext4, pinned to CPUs 0–1. Each fresh database
contained the same 50,000 events and 64 lookup rows. Three rounds
alternated engine order. Each query was prepared and run once before
30 cold/warm pairs. Every timed result matched the independent
fixture, for 2,160 verified results across all three storage modes.

EMDA's embedded timer covers prepared execution and result collection.
PostgreSQL's persistent `psql` session reports `\timing`, which includes
the local Unix-socket round trip and result receipt. The PostgreSQL
container used the heap with fsync, synchronous commit, full-page writes
and serializable isolation. It ran without JIT or parallel query, with
64 MiB shared buffers and synchronous I/O for backend accounting.

The EMDA driver requested file-cache eviction of its record log. For
PostgreSQL, the driver checkpointed the fixture, evicted both relations
and primary indexes from shared buffers, verified zero resident buffers
for them, and requested file-cache eviction of their main files.
Both paths sampled Linux storage-read counters outside the timed query.
The stores remained open with their catalog and prepared state available.
Every cold query issued storage reads. Every warm query recorded zero
storage reads. These measurements cover first access to evicted fixture
data while the database is open.

Figures are median / p95 in milliseconds over 90 samples per cell.

| Query | PostgreSQL cold | Ordinary EMDA cold | Checkpoint EMDA cold | PostgreSQL warm | Ordinary EMDA warm | Checkpoint EMDA warm |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Scan aggregate | 7.407 / 7.931 | 22.395 / 23.785 | 26.890 / 27.649 | 5.354 / 5.461 | 21.191 / 22.323 | 25.763 / 26.469 |
| Filtered aggregate | 6.252 / 7.551 | 23.358 / 24.746 | 28.229 / 29.391 | 3.862 / 5.290 | 22.333 / 23.205 | 27.150 / 28.372 |
| Grouped aggregate | 11.323 / 11.857 | 25.796 / 26.729 | 30.560 / 32.337 | 9.591 / 9.828 | 24.552 / 25.102 | 29.523 / 30.878 |
| Join and group | 11.834 / 12.605 | 46.973 / 49.283 | 51.492 / 53.661 | 9.918 / 10.268 | 45.893 / 48.067 | 50.465 / 51.921 |

PostgreSQL led all four cold and warm query medians. On this fixture,
the EMDA cold medians were 2.3–4.5× the PostgreSQL medians. The
cold reads consistently fetched 2.12 MiB for PostgreSQL and
5.23 MiB for EMDA. The storage-read difference explains part of the
cold comparison. The gap persisted with both datasets warm.

Reproduce the PostgreSQL run on Linux with a locally available
`postgres:19.0-bookworm` image and a work directory on the target
filesystem. Both commands use the same workload manifest.

```sh
python3 -m scripts.benchmarks.sql_analytical "$WORK/workload.json"
python3 -m scripts.benchmarks.sql_analytical_postgres_cold \
  "$WORK/workload.json" --work "$WORK"
cargo build --locked --release --example sql_analytical_bench
TMPDIR="$WORK" taskset -c 0-1 target/release/examples/sql_analytical_bench \
  "$WORK/workload.json" --compare-log-cache
```

The [raw archive](raw-results.tar.gz) contains individual timings,
storage counters, versions, hashes, and the verified fixture.

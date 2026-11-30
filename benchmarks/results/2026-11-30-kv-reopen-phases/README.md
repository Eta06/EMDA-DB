# Durable KV clean reopen and verification

Earlier [RyzenServer results](../2026-11-30-kv-ryzen-32m/README.md) timed
engine open and full value verification together. This diagnostic
times them separately. The write workload and exact verification
remain the same. It uses 16 clients pinned to CPUs 0–1, atomic
batches of 1,000 unique 8-byte keys with 64-byte values, and fresh
fixtures on RyzenServer's virtio ext4 volume.

EMDA uses the preallocated embedded store with independent log and
boundary syncs. SQLite 3.54.1 is embedded, with WAL, FULL synchronous
mode, and a 15-second busy timeout. Both close cleanly before the
reopen timer starts. EMDA's open replays the log and rebuilds its
in-memory index. SQLite's open includes connection setup and PRAGMAs.
The verification timer includes ordered reads and exact comparison
of every key and value. It uses paged `Store::scan` for EMDA and an
ordered cursor for SQLite. These timings describe a clean restart
immediately after a write workload on the same host.

## Phase attribution

One run per engine and scale using the timing-instrumented baseline
`88fdb6a8`. The four runs verified 73,728,000 exact pairs.

| Keys | Engine | Reopen (s) | Verify (s) | Write keys/s | Write p50 / p95 / p99 (ms) | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 4,096,000 | EMDA | 1.814238 | 0.691 | 902,816 | 17.202 / 25.420 / 30.575 | 6.84 | 363.71 |
| 4,096,000 | SQLite | 0.000493 | 0.575 | 346,759 | 5.496 / 38.053 / 836.608 | 5.62 | 19.30 |
| 32,768,000 | EMDA | 16.778989 | 5.273 | 867,414 | 17.458 / 27.896 / 34.722 | 59.84 | 2,568.57 |
| 32,768,000 | SQLite | 0.000522 | 4.475 | 330,273 | 6.379 / 136.707 / 1,037.683 | 49.43 | 28.01 |

At 32,768,000 keys, open accounted for 76% of EMDA's combined
22.052 seconds. The verification phase alone took 5.273 seconds
for EMDA and 4.475 seconds for SQLite.

## Short-key replay

Commit `cd2c6322` makes each short-key put in unrestricted replay
use one index lookup. Inline keys need no heap allocation, and
inserting over an existing key replaces its location. Keys longer
than 15 bytes and replay with live-index entry or byte limits use
the existing lookup. Replay verifies records and values, applies
batches atomically, and enforces witnessed boundaries.

The candidate passed 41 recovery, checkpoint, atomic-batch, and
preallocated-log tests on Linux. Formatting and warnings-denied
Clippy for the library and benchmark passed on macOS.

### 4,096,000 keys

Three alternating A/B rounds verified 24,576,000 exact key/value
pairs. The candidate reopened faster in all three paired rounds.
Median reopen time fell **40.0%**, from 1.836 to 1.101 seconds.
The table gives median run metrics and pooled write latencies.

| Build | Reopen (s) | Verify (s) | Write keys/s | Write p50 / p95 / p99 (ms) | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 1.836 | 0.666 | 1,070,553 | 14.987 / 21.856 / 25.273 | 6.56 | 364.49 |
| Candidate | 1.101 | 0.651 | 1,259,945 | 13.285 / 20.473 / 24.193 | 5.25 | 356.19 |

CPU and RSS cover the full run. The timed writes begin with an empty
store and finish before replay. Write timings are paired controls for
run-to-run variation.

### 32,768,000 keys

One paired repeat verified 65,536,000 exact key/value pairs.
Open fell **35.9%**, from 15.004 to 9.616 seconds. Full verification
took 0.455 seconds longer in this repeat, and combined reopen and
verification fell **25.1%**, from 19.691 to 14.757 seconds.

| Build | Reopen (s) | Verify (s) | Write keys/s | Write p50 / p95 / p99 (ms) | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 15.004 | 4.687 | 959,325 | 16.358 / 22.888 / 26.476 | 55.83 | 2,526.39 |
| Candidate | 9.616 | 5.142 | 958,170 | 15.626 / 26.154 / 29.770 | 52.02 | 2,542.49 |

Write p99 was 12.4% higher in the candidate run and write throughput
was 0.12% lower. The 32,768,000-key figures are one paired observation.

## Reproduction

Build `durable_kv_write_bench` in release mode at each revision.
Use a fresh scratch directory on the target filesystem as `TMPDIR`.
The following commands reproduce the two embedded phase measurements
at 32,768,000 keys. Use `256` in place of `2048` for 4,096,000 keys.

```sh
taskset -c 0,1 ./durable_kv_write_bench emda 16 2048 1000 --preallocated --scale
EMDA_BENCH_SQLITE_BUSY_TIMEOUT_SECONDS=15 \
  taskset -c 0,1 ./durable_kv_write_bench sqlite 16 2048 1000 --scale
```

For the SQLite command, link the [verified 3.54.1 amalgamation](../2026-11-30-kv-ryzen-32m/README.md).
The [raw archive](raw-results.tar.gz) includes every latency sample,
the measured phase times, process CPU and memory, and runner scripts.

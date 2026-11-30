# Inline short keys in durable KV commit preparation

This experiment starts from `65ba5b06`. It stores short keys inline
in pending-write tracking, point put preparation, and atomic batch
updates. Point deletes borrow the key from the encoded record.
The commit log format, file syncs and publication sequence match
the baseline. The candidate passed 63 targeted tests on Linux
including atomic batch durability, independent boundary recovery,
key admission, read-set validation, waiter coordination, and
byte ordering of inline keys. Warnings-denied Clippy passed for
the library and benchmark on macOS.

Both EMDA executables ran the preallocated store on the Pi 5
NVMe ext4 fixture. The embedded competitor was SQLite 3.54.1 WAL
with FULL synchronization and a 15-second busy timeout. Five
rotated rounds at one, three and sixteen clients wrote 1,000
distinct keys per client, with an immediate read after each write.
Three alternating rounds at sixteen clients compared both EMDA
builds on 4,096,000 keys per run in atomic groups of 1,000.
All cases used CPUs 0–1. All 51 cases verified **24,876,000 exact
key/value pairs** on clean reopen, with zero retries.

The three-client paired median increased **22.44 µs against baseline**
and **27.04 µs against SQLite**. The candidate improved the
sixteen-client paired median against baseline in all five rounds
by a median of **5.19 µs**. It trailed SQLite's paired sixteen-client
median by **93.06 µs** while leading completion and p99 in all five
rounds. The one-client paired median and completion led SQLite in
all five rounds.

At 4,096,000 keys, candidate throughput rose from **778,505 to
838,174 keys/s**, CPU fell from **7.661 to 6.666 seconds**, and peak
RSS rose from **374.78 to 405.19 MiB**. The candidate led the paired
median, p99 and completion in all three batch rounds. These results
measure the combined patch. The engine retains the baseline
point-write path while the batch preparation change is tested on its own.

## Latency and resources

Percentiles pool successful request samples within each cell. Wall
time, CPU, and RSS are medians of per-run observations. CPU and RSS
include setup through exact reopen verification.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 474.02 / 592.57 / 612.87 | 1.43 / 7.54 / 8.70 | 479.72 | 2,085 | 0.038 | 2.98 |
| mixed | 1 | candidate | 478.35 / 514.96 / 631.26 | 1.48 / 3.48 / 5.85 | 493.83 | 2,025 | 0.038 | 2.98 |
| mixed | 1 | sqlite | 1,087.63 / 1,333.31 / 2,151.40 | 4.67 / 19.59 / 24.20 | 984.72 | 1,016 | 0.036 | 4.38 |
| mixed | 3 | baseline | 489.57 / 579.28 / 988.00 | 1.48 / 3.35 / 5.63 | 513.27 | 5,845 | 0.070 | 3.52 |
| mixed | 3 | candidate | 502.90 / 657.00 / 745.61 | 1.59 / 7.28 / 9.26 | 512.74 | 5,851 | 0.094 | 3.50 |
| mixed | 3 | sqlite | 495.78 / 1,195.55 / 1,858.77 | 5.30 / 15.61 / 23.89 | 2,291.00 | 1,309 | 0.133 | 5.06 |
| mixed | 16 | baseline | 565.50 / 755.55 / 1,327.16 | 1.35 / 7.15 / 33.04 | 578.24 | 27,670 | 0.185 | 7.67 |
| mixed | 16 | candidate | 552.70 / 608.13 / 854.79 | 1.33 / 13.09 / 32.09 | 573.93 | 27,878 | 0.181 | 7.17 |
| mixed | 16 | sqlite | 461.68 / 1,130.03 / 1,482.66 | 4.39 / 15.43 / 22.43 | 10,264.30 | 1,559 | 0.612 | 10.14 |
| batch | 16 | baseline | 20,012.07 / 28,004.12 / 36,850.05 | — | 5,261.37 | 778,505 | 7.661 | 374.78 |
| batch | 16 | candidate | 18,746.33 / 24,354.57 / 29,898.63 | — | 4,886.81 | 838,174 | 6.666 | 405.19 |

| Workload | Clients | Opponent | Median p50 delta (µs) | p50 wins | p99 wins | Completion wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | -1.30 | 3/5 | 2/5 | 3/5 |
| mixed | 1 | sqlite | -609.22 | 5/5 | 4/5 | 5/5 |
| mixed | 3 | baseline | +22.43 | 1/5 | 3/5 | 2/5 |
| mixed | 3 | sqlite | +27.04 | 2/5 | 5/5 | 5/5 |
| mixed | 16 | baseline | -5.19 | 5/5 | 2/5 | 2/5 |
| mixed | 16 | sqlite | +93.06 | 0/5 | 5/5 | 5/5 |
| batch | 16 | baseline | -1,275.79 | 3/3 | 3/3 | 3/3 |

The [prior full competitor matrix](../2026-11-30-kv-current-refresh-mixed/README.md)
covers LMDB and Redis TCP. The current experiment keeps both EMDA
and SQLite embedded. It addresses the original SQLite latency gaps
at three and sixteen clients. Both gaps remain open.

[Verified summary](summary.json) ·
[Raw results, candidate patch, test log and benchmark scripts](raw-results.tar.gz)

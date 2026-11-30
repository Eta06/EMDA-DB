# Current durable KV at 4,096,000 keys on native Pi 5

This follows the [published batch build's short matrix](../2026-11-30-kv-published-batch-matched/README.md)
on Pi 5 NVMe ext4. Sixteen clients each submitted 256 atomic
requests of 1,000 keys. Three rotations compared the current
batch code in `09363e10` with the pre-change EMDA control and
three pinned engines. Both EMDA binaries wait for the log and
independent commit-boundary syncs before acknowledgement.

EMDA, SQLite 3.54.1 and LMDB 1.0.2 ran embedded on CPUs 0–1.
SQLite used WAL/FULL with a fifteen-second busy timeout. LMDB
synchronized data and metadata. Redis 8.12.0 used loopback TCP,
AOF, and appendfsync=always, with its server on CPUs 2–3.
Client CPU and peak RSS cover setup through verification.
Redis server CPU covers the write window. All 15 scale cases
verified 61,440,000 exact pairs after reopen or Redis restart.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | EMDA control | 25.430 / 55.393 / 91.610 | 6.184 | 662,373 | 11.209 | 602.11 | — |
| 16 | SQLite | 2.830 / 12.822 / 533.553 | 12.825 | 319,365 | 7.542 | 17.80 | — |
| 16 | LMDB | 50.730 / 100.984 / 147.559 | 13.461 | 304,277 | 8.791 | 584.20 | — |
| 16 | Redis TCP client | 55.122 / 97.428 / 120.085 | 15.008 | 272,927 | 28.391 | 51.70 | 10.316 / 525.06 |
| 16 | EMDA candidate | 24.490 / 29.631 / 34.637 | 6.130 | 668,235 | 11.167 | 678.48 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 16 | SQLite | 0/3 | 3/3 | 3/3 | +21,251.28 | -6,695.85 |
| 16 | LMDB | 3/3 | 3/3 | 3/3 | -26,684.03 | -7,173.72 |
| 16 | Redis TCP client | 3/3 | 3/3 | 3/3 | -31,550.63 | -8,918.72 |

The current EMDA build completed every paired workload sooner
than the three competitors and led their paired batch p99s
in every rotation. Its 668,235 keys/s was about 2.09× SQLite,
2.20× LMDB and 2.45× Redis over loopback. SQLite led every
paired write median and used 17.80 MiB peak RAM. EMDA used
678.48 MiB peak RAM. Redis client and server RAM are reported
separately.

Against the EMDA control, the current build won two of three
paired medians and completion windows. Its pooled p99 fell
from 91.61 to 34.64 ms, with only one of three paired p99 wins.
The candidate's peak RAM was higher in all three pairs. Its
median peak was 678.48 MiB versus 602.11 MiB for the control.
These batches exercise the published preparation change.
The short single-key benchmark tracks the two remaining
competitive write-median gaps.

[Summary and paired deltas](summary.json) · [Raw results and runner](raw-results.tar.gz)

# Pi three-client repeat with inline queue keys

This eleven-round follow-up on Pi 5 NVMe ext4 used the same
inline queue binary, preallocated control and pinned competitors.
All 55 cases verified 165,000 exact reopened key/value pairs.
Each client wrote 1,000 distinct keys and immediately checked
the value after each durable write.

EMDA used the preallocated Store and waited for both independent
file syncs. SQLite 3.54.1 used WAL/FULL and a 15-second lock wait.
LMDB 1.0.2 synchronized data and metadata and ran embedded with EMDA
and SQLite on CPUs 0–1. Redis 8.12.0 used loopback TCP and AOF
with `appendfsync=always`, with its server on CPUs 2–3. Process
CPU and peak RSS include setup through reopen verification.
Redis server CPU covers the timed window.

The candidate's pooled write p50 was 488.351 µs versus
493.110 µs for SQLite. SQLite led ten of eleven paired round
medians. The median paired difference was 20.056 µs in SQLite's
favor, so this repeat does not establish an EMDA three-client
latency lead. The pool and paired statistics weight the
request distributions differently.

The candidate completed the workload first in every paired
round, with a median window of 0.496 s versus 2.208 s for
SQLite. Against the EMDA control it used less peak memory
and had a lower pooled write median. Its write p99 increased
from 0.880 to 0.917 ms. This is a separate repeat of the
[five-round confirmation](../2026-11-30-kv-pi-inline-queue-matched/README.md).

| Clients | Target | EMDA candidate (ms) | Closest competitor (ms) | Paired wins |
| ---: | --- | ---: | --- | ---: |
| 3 | p50 | 0.488 | SQLite 0.493 | 1/11 |
| 3 | completion | 496.374 | SQLite 2207.691 | 11/11 |

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA control | 0.493 / 0.608 / 0.880 | 0.497 | 6,032 | 0.067 | 3.84 | — |
| 3 | EMDA candidate | 0.488 / 0.785 / 0.917 | 0.496 | 6,044 | 0.067 | 3.52 | — |
| 3 | SQLite | 0.493 / 1.198 / 1.831 | 2.208 | 1,359 | 0.105 | 5.08 | — |
| 3 | LMDB | 3.044 / 5.784 / 7.881 | 3.136 | 956 | 0.297 | 18.73 | — |
| 3 | Redis TCP client | 2.117 / 2.868 / 5.305 | 3.142 | 955 | 1.119 | 32.91 | 0.208 / 25.38 |

| Round | Candidate p50 (µs) | SQLite p50 (µs) | Candidate minus SQLite (µs) |
| ---: | ---: | ---: | ---: |
| 1 | 490.452 | 461.443 | +29.010 |
| 2 | 496.322 | 462.128 | +34.195 |
| 3 | 479.814 | 471.786 | +8.028 |
| 4 | 783.239 | 614.794 | +168.445 |
| 5 | 497.721 | 477.666 | +20.055 |
| 6 | 489.980 | 465.406 | +24.574 |
| 7 | 472.980 | 466.240 | +6.740 |
| 8 | 486.554 | 473.147 | +13.407 |
| 9 | 513.341 | 471.286 | +42.056 |
| 10 | 470.629 | 481.082 | -10.453 |
| 11 | 476.165 | 474.563 | +1.602 |

Each row below summarizes per-client write medians. For each
round, the fastest and slowest medians are taken across clients.
The table reports the median across rounds for each endpoint
and its ratio.

| Clients | Engine | Fastest client p50 (ms) | Slowest client p50 (ms) | Spread |
| ---: | --- | ---: | ---: | ---: |
| 3 | EMDA candidate | 0.490 | 0.490 | 1.00× |
| 3 | EMDA control | 0.491 | 0.492 | 1.00× |
| 3 | LMDB | 3.014 | 3.064 | 1.02× |
| 3 | Redis TCP client | 1.966 | 2.161 | 1.09× |
| 3 | SQLite | 0.458 | 1.087 | 2.38× |

[Summary](summary.json) includes read latency and paired round
counts. The [raw archive](raw-results.tar.gz) retains the
original samples and exact invocation.

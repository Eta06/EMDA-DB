# Split durable KV request latency on the packed engine

The packed Store and SQLite ran on Pi 5 NVMe ext4 using
CPUs 0–1. SQLite 3.54.1 used WAL/FULL and a 15-second busy
timeout. Five rotated rounds used the packed control, the
instrumented build with tracing off and on, and SQLite. Each
client wrote 1,000 distinct keys and immediately read them.
All **40 cases verified 380,000 exact key/value pairs** on
reopen, with **95,000 complete request traces**.

The trace records benchmark start and return on the same
monotonic clock as queue admission and the point before
retirement and wake. Every key's six nonoverlapping phases
sum exactly to its recorded request time. Retirement and return
includes the bookkeeping and probe work after the pre-wake
timestamp. Collection overlaps queue time and is kept separate.

| Clients | SQLite reference (µs) | Traced EMDA p50 (µs) | Sync alone (µs) | EMDA without queue and return (µs) | Required sync reduction (µs) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 470.68 | 492.96 | 472.59 | 479.80 | 22.28 |
| 16 | 464.44 | 566.83 | 483.50 | 504.18 | 102.39 |

The reference is the median of SQLite's five round medians,
with no instrumentation. Only 5,378 of 80,000 traced requests
at sixteen clients had a sync interval below that reference.
Removing the measured queue and return intervals from every
request still leaves a median gap of 39.74 µs. The required
reduction holds all other observed phases fixed, including
the original batching and device timings. It describes this
run and does not establish a universal storage lower bound.

The uninstrumented packed binary trailed SQLite on paired
write median by 18.26 µs at three clients and 100.28 µs at
sixteen. At sixteen clients tracing raised process CPU from
0.188 to 0.436 s in the same executable, including the work
of emitting and verifying the trace. The uninstrumented
comparisons establish relative engine performance. The
instrumented cases locate time within the request.

| Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | control | 500.11 / 634.59 / 858.72 | 1.65 / 3.33 / 8.24 | 520.58 | 5,763 | 0.087 | 3.50 |
| 3 | probe-off | 498.68 / 573.61 / 928.11 | 1.57 / 3.74 / 5.30 | 505.92 | 5,930 | 0.086 | 3.52 |
| 3 | probe-on | 492.96 / 581.22 / 979.76 | 1.48 / 4.70 / 6.74 | 504.38 | 5,948 | 0.111 | 3.78 |
| 3 | sqlite | 480.18 / 1198.28 / 1447.22 | 4.52 / 10.78 / 21.89 | 2,253.37 | 1,331 | 0.134 | 5.06 |
| 16 | control | 571.85 / 822.65 / 3418.71 | 1.37 / 9.44 / 33.35 | 589.42 | 27,145 | 0.192 | 7.16 |
| 16 | probe-off | 557.63 / 618.98 / 777.50 | 1.30 / 14.45 / 33.43 | 566.32 | 28,253 | 0.188 | 7.70 |
| 16 | probe-on | 566.83 / 779.31 / 1469.92 | 1.33 / 11.56 / 34.76 | 570.30 | 28,056 | 0.436 | 8.27 |
| 16 | sqlite | 464.61 / 1134.66 / 1392.05 | 4.35 / 12.00 / 20.76 | 10,239.32 | 1,563 | 0.594 | 9.62 |

| Clients | Phase | p50 / p95 / p99 (µs) |
| ---: | --- | ---: |
| 3 | whole request | 492.96 / 581.22 / 979.76 |
| 3 | before admission | 0.80 / 2.17 / 3.02 |
| 3 | queue | 7.26 / 17.82 / 26.80 |
| 3 | append | 4.82 / 20.00 / 30.72 |
| 3 | sync | 472.59 / 514.70 / 711.98 |
| 3 | publication | 1.28 / 6.81 / 10.70 |
| 3 | retirement and return | 5.46 / 18.96 / 32.02 |
| 3 | collection overlapping queue | 8.85 / 21.54 / 27.37 |
| 16 | whole request | 566.83 / 779.31 / 1469.92 |
| 16 | before admission | 1.00 / 59.33 / 107.17 |
| 16 | queue | 25.83 / 58.17 / 369.46 |
| 16 | append | 7.59 / 20.11 / 30.68 |
| 16 | sync | 483.50 / 544.46 / 804.85 |
| 16 | publication | 6.00 / 17.24 / 24.93 |
| 16 | retirement and return | 35.37 / 75.19 / 137.46 |
| 16 | collection overlapping queue | 40.81 / 81.98 / 104.80 |

Process CPU and RSS include setup through exact reopen verification.

## Group occupancy at sixteen clients

The full groups accounted for 77,296 of 80,000 traced requests
(96.62%). The other 2,704 requests already had higher medians
for queue time and synchronization.

| Observed group | Requests | Write p50 (µs) | Queue p50 (µs) | Sync p50 (µs) |
| --- | ---: | ---: | ---: | ---: |
| 16 writes | 77,296 | 565.54 | 25.46 | 483.13 |
| Fewer than 16 writes | 2,704 | 740.53 | 57.74 | 536.65 |

The benchmark observed these group sizes during normal collection.
Changing the group cap would also change queueing and device timing.


[Verified phase distributions and tail samples](summary.json) ·
[Per-request timings, source recipe and reproduction commands](raw-results.tar.gz).

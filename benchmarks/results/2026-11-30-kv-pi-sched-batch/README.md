# SCHED_BATCH and SCHED_OTHER for durable KV on Pi 5

The benchmark used the native Pi 5 NVMe ext4 partition with CPUs
0–1 and static priority zero. Both policies ran the same packed
EMDA executable with the preallocated Store and independent
log and boundary syncs. SQLite 3.54.1 used the same embedded
binary with WAL/FULL and a 15-second busy timeout. The launcher
set each case's policy using `chrt`; host defaults were unchanged.
[Linux scheduling policies](https://man7.org/linux/man-pages/man7/sched.7.html)

Each client wrote and immediately read 1,000 distinct keys.
Four rotations of both engines and policies ran at three and
sixteen clients. **All 32 cases verified 304,000 exact reopened
pairs**. An additional smoke run under each policy verified
the class and CPU affinity of all 18 EMDA threads, including
the main thread, 16 clients and the sync worker. Those smoke
runs verified another 32,000 reopened pairs and are excluded
from the timing matrix.

Percentiles pool samples. Window, CPU and peak RSS use round
medians. CPU and RSS cover setup through verification.

| Clients | Engine and scheduler | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA batch | 484.37 / 560.61 / 1,375.88 | 1.50 / 2.48 / 4.91 | 491.51 | 6,104 | 0.067 | 3.53 |
| 3 | EMDA other | 489.28 / 524.65 / 553.05 | 1.54 / 2.26 / 2.87 | 493.38 | 6,081 | 0.067 | 3.54 |
| 3 | SQLite batch | 473.00 / 1,212.31 / 2,734.84 | 4.37 / 10.22 / 19.85 | 2,288.60 | 1,311 | 0.113 | 5.11 |
| 3 | SQLite other | 503.70 / 1,202.44 / 1,523.72 | 5.26 / 17.09 / 21.91 | 2,276.20 | 1,318 | 0.144 | 5.10 |
| 16 | EMDA batch | 556.02 / 596.11 / 620.91 | 1.30 / 2.61 / 4.04 | 562.33 | 28,453 | 0.177 | 6.92 |
| 16 | EMDA other | 570.11 / 774.65 / 2,415.83 | 1.46 / 8.98 / 36.72 | 591.33 | 27,057 | 0.225 | 7.09 |
| 16 | SQLite batch | 461.80 / 1,136.65 / 2,217.05 | 4.26 / 8.31 / 17.24 | 10,602.02 | 1,509 | 0.544 | 9.86 |
| 16 | SQLite other | 463.98 / 1,133.74 / 1,491.37 | 4.32 / 14.69 / 21.44 | 10,185.35 | 1,571 | 0.597 | 10.38 |

| Clients | Variant | Reference | Paired p50 / p99 change (µs) | Paired window change (ms) | p50 / p99 / window wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | EMDA other | SQLite other | -19.02 / -916.08 | -1,775.85 | 3/4 / 4/4 / 4/4 |
| 3 | EMDA batch | SQLite batch | +19.69 / -701.37 | -1,717.65 | 1/4 / 3/4 / 4/4 |
| 3 | EMDA batch | EMDA other | +0.53 / -18.39 | -0.15 | 2/4 / 2/4 / 2/4 |
| 3 | SQLite batch | SQLite other | -37.50 / +836.51 | +9.62 | 3/4 / 2/4 / 2/4 |
| 16 | EMDA other | SQLite other | +116.13 / -631.02 | -9,522.83 | 0/4 / 3/4 / 4/4 |
| 16 | EMDA batch | SQLite batch | +95.78 / -1593.22 | -10,038.94 | 0/4 / 4/4 / 4/4 |
| 16 | EMDA batch | EMDA other | -21.71 / -200.81 | -30.45 | 3/4 / 4/4 / 4/4 |
| 16 | SQLite batch | SQLite other | -1.36 / +746.51 | +360.23 | 3/4 / 0/4 / 0/4 |

At sixteen clients, `SCHED_BATCH` reduced EMDA's paired write
median by 21.71 µs in three of four rounds, its paired p99
by 200.81 µs, and its paired window by 30.45 ms. It won all
four paired p99 and completion comparisons against EMDA's
`SCHED_OTHER`. Measured read p95 fell from 8.98 to 2.61 µs,
process CPU from 0.225 to 0.177 s, and throughput rose from
27,057 to 28,453 keys/s. SQLite still led every paired
sixteen-client write median with either policy. EMDA's
paired median disadvantage with `SCHED_BATCH` was 95.78 µs.

At three clients the median paired change for EMDA was
+0.53 µs. EMDA's pooled p99 rose from 553 to 1,376 µs.
SQLite's paired three-client median fell 37.50 µs when
that engine used the same policy, and EMDA led only one of
the four paired medians. EMDA led every paired completion
against SQLite at both client counts and with both policies.
These four rounds establish a promising sixteen-client tail
result and a three-client regression in the same trial.
The engine and deployment defaults continue to use the
existing scheduling policy.

[Verified timing summary](summary.json) · [Thread policy checks](policy.json)
· [Raw measurement and replay files](raw-results.tar.gz)

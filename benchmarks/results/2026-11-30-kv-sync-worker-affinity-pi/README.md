# Sync worker placement on native Pi 5 NVMe

This repeats the [Atlas affinity probe](../2026-11-30-kv-sync-worker-affinity/README.md)
on native NVMe ext4. The benchmark runs entirely within CPUs
0–1. A libc interposer restricts only the log sync worker
to CPU 0 or 1 at its first sync. The probe control loads
the same interposer and leaves affinity unchanged. Bare
runs the same binary without the interposer. Independent
log and commit-boundary syncs still precede acknowledgement.

Seven rotated rounds at three and sixteen clients each wrote
1,000 distinct keys per client and checked immediate reads.
SQLite 3.54.1 used embedded WAL/FULL and a fifteen-second
busy timeout. The logs confirmed the intended worker affinity
on every interposed run. All 70 cases verified 665,000 exact
reopened pairs. CPU and RSS include setup through verification.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | bare | 490.33 / 531.72 / 598.13 | 1.50 / 2.67 / 3.91 | 503.05 | 5,964 | 0.069 | 3.52 |
| 3 | probe | 486.96 / 526.35 / 626.78 | 1.54 / 2.80 / 4.32 | 496.48 | 6,043 | 0.070 | 3.55 |
| 3 | cpu0 | 491.05 / 531.11 / 865.13 | 1.46 / 2.39 / 3.76 | 508.41 | 5,901 | 0.068 | 3.55 |
| 3 | cpu1 | 490.31 / 534.76 / 610.02 | 1.50 / 2.85 / 4.50 | 504.73 | 5,944 | 0.071 | 3.55 |
| 3 | sqlite | 470.50 / 1178.03 / 1438.38 | 4.41 / 8.37 / 13.95 | 2,210.19 | 1,357 | 0.103 | 5.06 |
| 16 | bare | 559.11 / 646.11 / 1071.16 | 1.39 / 18.43 / 37.28 | 580.75 | 27,550 | 0.197 | 7.61 |
| 16 | probe | 557.29 / 618.29 / 797.59 | 1.35 / 18.37 / 35.59 | 577.31 | 27,715 | 0.197 | 7.12 |
| 16 | cpu0 | 566.57 / 682.42 / 1421.26 | 1.39 / 12.74 / 36.59 | 613.53 | 26,078 | 0.224 | 7.08 |
| 16 | cpu1 | 555.46 / 626.05 / 820.18 | 1.39 / 19.30 / 37.85 | 573.76 | 27,886 | 0.199 | 7.72 |
| 16 | sqlite | 460.72 / 1128.61 / 1288.90 | 4.39 / 7.91 / 12.17 | 10,042.19 | 1,593 | 0.541 | 10.14 |

| Clients | Mode | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | probe | bare | 6/7 | 3/7 | 4/7 | -1.59 |
| 3 | cpu0 | probe | 3/7 | 2/7 | 1/7 | +7.30 |
| 3 | cpu0 | sqlite | 1/7 | 7/7 | 7/7 | +18.30 |
| 3 | cpu1 | probe | 3/7 | 4/7 | 2/7 | +7.58 |
| 3 | cpu1 | sqlite | 1/7 | 7/7 | 7/7 | +26.37 |
| 16 | probe | bare | 3/7 | 5/7 | 4/7 | +2.13 |
| 16 | cpu0 | probe | 4/7 | 0/7 | 0/7 | -0.83 |
| 16 | cpu0 | sqlite | 0/7 | 4/7 | 7/7 | +102.87 |
| 16 | cpu1 | probe | 5/7 | 4/7 | 3/7 | -7.59 |
| 16 | cpu1 | sqlite | 0/7 | 6/7 | 7/7 | +95.24 |

At sixteen clients, CPU 1 lowered the paired write median by
7.59 µs versus the interposed control, with five wins in seven
rounds. Pooled p99 rose from 798 to 820 µs and only three
rounds completed earlier. CPU 0 raised the pooled p99 and lost
all seven paired completion windows at sixteen clients. At
three clients both fixed assignments raised paired medians
and won only one round each against SQLite. SQLite won every
sixteen-client write median. EMDA completed all paired workloads
ahead of SQLite. The evidence does not support fixing the
worker affinity by default.

[Summary and paired deltas](summary.json) · [Raw results and source](raw-results.tar.gz)

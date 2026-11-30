# Release private KV waiters before pending-key retirement

The probe wakes private waiters once both independent file
syncs and index publication have succeeded, before retiring
pending keys. The leader still holds the queue mutex during
retirement. New admissions and read-set validation still
take that mutex. The policy applies only to groups of at least
four small single mutations. The control and active policy
use the same executable.

The matrix on Pi 5 NVMe ext4 used CPUs 0–1 for all builds.
SQLite 3.54.1 used WAL/FULL and a 15-second busy timeout.
The 96 cases paired single-key writes with immediate reads
at one, three and sixteen clients, and 1,024,000-key cases
with 1,000 keys per atomic batch. All cases reopened and
verified **12,864,000 exact key/value pairs**. All-target
Clippy with warnings denied and 52 tests passed.

At sixteen clients early wake changed the paired write
median by −2.72 µs against the same binary with the policy
disabled, with four wins in seven rounds. It trailed the
current engine by 9.43 µs and SQLite by 96.15 µs on the
paired median. SQLite led all seven medians, while EMDA
finished each of those paired workloads sooner. At three
clients early wake beat SQLite's write median in two of nine
rounds. The sixteen-client pooled p99 fell from 1.819 ms to
1.170 ms versus the same-binary control, with three p99 wins
in seven paired rounds. The one- and three-client cases and
the atomic-batch workload do not qualify for early wake.
Those cases measure control-path and run variability.
The engine retains its existing wake order.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) | Reopen and verify (ms) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | EMDA current | 481.70 / 533.72 / 950.07 | 2.06 / 4.80 / 7.59 | 497.93 | 2,008 | 0.064 | 3.00 | 4.04 |
| mixed | 1 | probe disabled | 484.43 / 509.61 / 534.81 | 1.37 / 2.31 / 3.37 | 500.25 | 1,999 | 0.039 | 3.03 | 3.16 |
| mixed | 1 | private before retire | 478.24 / 515.15 / 1145.65 | 1.37 / 3.65 / 22.07 | 480.52 | 2,081 | 0.039 | 3.02 | 3.25 |
| mixed | 1 | SQLite | 1089.31 / 1209.83 / 1823.00 | 5.68 / 9.48 / 28.96 | 996.23 | 1,004 | 0.053 | 4.42 | — |
| mixed | 3 | EMDA current | 490.81 / 526.31 / 615.59 | 1.44 / 2.87 / 4.37 | 506.51 | 5,923 | 0.065 | 3.53 | 4.59 |
| mixed | 3 | probe disabled | 488.09 / 513.78 / 591.96 | 1.41 / 1.91 / 3.11 | 495.83 | 6,050 | 0.066 | 3.55 | 4.73 |
| mixed | 3 | private before retire | 488.96 / 538.89 / 679.15 | 1.43 / 2.93 / 4.56 | 496.87 | 6,038 | 0.065 | 3.55 | 4.62 |
| mixed | 3 | SQLite | 472.68 / 1197.94 / 1609.88 | 4.33 / 11.87 / 18.70 | 2,279.38 | 1,316 | 0.119 | 5.11 | — |
| mixed | 16 | EMDA current | 557.70 / 666.74 / 1661.55 | 1.33 / 12.24 / 34.11 | 582.13 | 27,485 | 0.190 | 7.08 | 16.93 |
| mixed | 16 | probe disabled | 570.76 / 888.11 / 1818.66 | 1.41 / 12.76 / 36.37 | 607.72 | 26,328 | 0.202 | 7.09 | 17.97 |
| mixed | 16 | private before retire | 571.24 / 683.13 / 1170.40 | 1.31 / 3.48 / 33.54 | 609.56 | 26,248 | 0.200 | 7.64 | 16.85 |
| mixed | 16 | SQLite | 461.17 / 1142.68 / 1806.20 | 4.43 / 8.96 / 14.06 | 10,216.45 | 1,566 | 0.552 | 10.09 | — |
| batch | 16 | EMDA current | 22486.69 / 29602.82 / 55130.04 | — | 1,487.21 | 688,540 | 2.235 | 100.09 | 945.42 |
| batch | 16 | probe disabled | 22112.95 / 26422.81 / 66234.40 | — | 1,423.51 | 719,350 | 2.210 | 106.22 | 953.93 |
| batch | 16 | private before retire | 22445.15 / 27033.12 / 29933.60 | — | 1,412.71 | 724,848 | 2.224 | 109.42 | 953.89 |
| batch | 16 | SQLite | 2800.57 / 8580.92 / 1335496.76 | — | 4,150.03 | 246,745 | 1.819 | 11.12 | — |

| Workload | Clients | Build | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | EMDA current | SQLite | 5/5 | 3/5 | 5/5 | -607.29 |
| mixed | 1 | probe disabled | EMDA current | 1/5 | 4/5 | 3/5 | +2.26 |
| mixed | 1 | private before retire | probe disabled | 5/5 | 1/5 | 3/5 | -2.67 |
| mixed | 1 | private before retire | EMDA current | 4/5 | 3/5 | 3/5 | -0.57 |
| mixed | 1 | private before retire | SQLite | 5/5 | 4/5 | 5/5 | -608.80 |
| mixed | 3 | EMDA current | SQLite | 3/9 | 9/9 | 9/9 | +23.74 |
| mixed | 3 | probe disabled | EMDA current | 5/9 | 3/9 | 4/9 | -1.50 |
| mixed | 3 | private before retire | probe disabled | 2/9 | 4/9 | 2/9 | +3.63 |
| mixed | 3 | private before retire | EMDA current | 5/9 | 4/9 | 4/9 | -0.69 |
| mixed | 3 | private before retire | SQLite | 2/9 | 8/9 | 9/9 | +18.46 |
| mixed | 16 | EMDA current | SQLite | 0/7 | 4/7 | 7/7 | +89.93 |
| mixed | 16 | probe disabled | EMDA current | 2/7 | 4/7 | 2/7 | +13.20 |
| mixed | 16 | private before retire | probe disabled | 4/7 | 3/7 | 4/7 | -2.72 |
| mixed | 16 | private before retire | EMDA current | 1/7 | 3/7 | 2/7 | +9.43 |
| mixed | 16 | private before retire | SQLite | 0/7 | 5/7 | 7/7 | +96.15 |
| batch | 16 | EMDA current | SQLite | 0/3 | 3/3 | 3/3 | +19839.84 |
| batch | 16 | probe disabled | EMDA current | 2/3 | 3/3 | 3/3 | -329.94 |
| batch | 16 | private before retire | probe disabled | 2/3 | 1/3 | 2/3 | -368.72 |
| batch | 16 | private before retire | EMDA current | 1/3 | 3/3 | 2/3 | +259.33 |
| batch | 16 | private before retire | SQLite | 0/3 | 3/3 | 3/3 | +19375.94 |

A separate instrumented AtlasServer test held the first and
second commit groups before sync, then held retirement after
the private wake signal. No waiter completed before sync.
An eligible writer acknowledged and read its new value while
retirement was held. A reader attempting to commit against
an earlier observation waited and returned a conflict. The
staged receipt remained absent and the Store reopened to
verify all nine committed keys and values.

[Verified measurements](summary.json) ·
[Exact timings, source and ordering test](raw-results.tar.gz).

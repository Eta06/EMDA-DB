# Repeat collector handoff on native Pi 5 storage

This repeats the [Atlas handoff experiment](../2026-11-30-kv-collector-handoff-atlas/README.md)
on native Pi 5 NVMe ext4 with CPUs 0–1. The last small
admission can lead only when a group is still collecting.
The earlier collector checks the generation before proceeding.
Both independent file syncs and index publication precede
acknowledgment. Tree and handoff use the same binary.

The five rotations per client count wrote and immediately
read 1,000 keys per client. Embedded SQLite 3.54.1 used
WAL/FULL and a fifteen-second busy timeout. All 30 timed
cases reopened and verified 285,000 pairs. Warnings-denied
all-target Clippy and 56 checks passed. The two untimed
checks counted 996 and 989 handoffs and verified another
19,000 pairs. CPU and RSS cover setup through verification.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | tree | 499.78 / 533.59 / 779.87 | 1.54 / 2.37 / 3.35 | 516.12 | 5,813 | 0.070 | 3.48 |
| 3 | handoff | 503.18 / 554.59 / 859.72 | 1.81 / 2.91 / 4.26 | 520.29 | 5,766 | 0.089 | 3.50 |
| 3 | sqlite | 473.26 / 1193.48 / 1323.68 | 4.78 / 8.05 / 11.43 | 2,210.28 | 1,357 | 0.112 | 5.06 |
| 16 | tree | 570.13 / 672.61 / 1204.64 | 1.41 / 7.89 / 37.31 | 604.35 | 26,475 | 0.214 | 7.17 |
| 16 | handoff | 570.16 / 668.61 / 1053.35 | 1.37 / 3.30 / 22.02 | 595.21 | 26,881 | 0.210 | 7.17 |
| 16 | sqlite | 460.41 / 1124.29 / 1368.68 | 4.37 / 7.68 / 13.54 | 10,093.61 | 1,585 | 0.541 | 9.62 |

| Clients | Handoff against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | tree | 2/5 | 3/5 | 3/5 | +7.41 |
| 3 | sqlite | 0/5 | 5/5 | 5/5 | +25.39 |
| 16 | tree | 2/5 | 3/5 | 2/5 | +0.96 |
| 16 | sqlite | 0/5 | 4/5 | 5/5 | +104.67 |

The write-median gains from Atlas did not replicate. Against
tree, the median paired delta was +7.41 µs at three clients
and +0.96 µs at sixteen. Both won only two paired medians.
At sixteen clients the pooled read p95 fell from 7.89 to
3.30 µs and pooled write p99 fell from 1,205 to 1,053 µs.
The candidate won only two of five paired completion windows
against the EMDA control at sixteen clients. SQLite retained
every concurrent write median while EMDA completed each paired
workload sooner. The handoff remains an experimental option.

[Summary and paired deltas](summary.json) · [Raw results and source](raw-results.tar.gz)

# Pending keys tracked through the commit queue on Pi 5

The experimental mode checks eligible pending keys through existing
completion objects. Ordinary mutations with keys up to 16 bytes may
skip the pending tree when they enter one of the first 32 queue
positions. FIFO order bounds the search to those positions and
the active group. Atomic batches, longer keys, and stores with
live-key quotas keep their tree entries. Both EMDA modes use a
separate commit-boundary file and wait for both file syncs before
publication. Tree and view share the new binary. Prior uses the
preceding independent-witness build as a second control.

The embedded comparison used native Pi 5 NVMe ext4 and CPUs 0–1.
Seven rotations at each client count issued 1,000 durable writes
and immediate reads per client. SQLite 3.54.1 used WAL/FULL and a
15-second busy timeout. All 56 cases reopened and verified 532,000
exact key/value pairs. Warnings-denied all-target Clippy and 56
tests passed with the view enabled, including read-set validation,
capacity limits, independent-witness recovery and waiter wakeups.
CPU and peak RSS cover setup through reopen.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 483.54 / 507.52 / 589.70 | 1.52 / 2.35 / 2.96 | 490.75 | 6,113 | 0.067 | 3.48 |
| 3 | tree | 484.76 / 506.20 / 549.29 | 1.46 / 1.76 / 2.94 | 494.38 | 6,068 | 0.066 | 3.48 |
| 3 | view | 487.28 / 518.18 / 559.07 | 1.52 / 2.17 / 2.91 | 492.66 | 6,089 | 0.066 | 3.50 |
| 3 | sqlite | 471.96 / 1186.98 / 1442.09 | 4.37 / 7.37 / 14.67 | 2,219.55 | 1,352 | 0.106 | 5.06 |
| 16 | prior | 561.78 / 639.33 / 891.37 | 1.41 / 17.11 / 35.44 | 579.67 | 27,602 | 0.191 | 7.17 |
| 16 | tree | 553.89 / 608.78 / 669.91 | 1.31 / 17.20 / 33.13 | 573.37 | 27,905 | 0.190 | 7.59 |
| 16 | view | 557.68 / 629.02 / 777.52 | 1.33 / 3.70 / 26.59 | 571.67 | 27,988 | 0.188 | 7.17 |
| 16 | sqlite | 459.56 / 1110.05 / 1206.09 | 4.32 / 6.85 / 9.52 | 10,038.42 | 1,594 | 0.502 | 10.14 |

| Clients | View against | Write p50 wins | Write p99 wins | Completion wins | Median paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 2/7 | 3/7 | 3/7 | +3.39 |
| 3 | tree | 2/7 | 2/7 | 2/7 | +4.32 |
| 3 | sqlite | 0/7 | 7/7 | 7/7 | +18.61 |
| 16 | prior | 4/7 | 2/7 | 5/7 | -5.61 |
| 16 | tree | 3/7 | 1/7 | 3/7 | +4.87 |
| 16 | sqlite | 0/7 | 7/7 | 7/7 | +95.87 |

With sixteen clients, the view reduced pooled read p95 from 17.20
to 3.70 µs against the same-binary tree. The write p50 increased
from 553.89 to 557.68 µs and p99 from 669.91 to 777.52 µs.
The view won only one of seven paired write p99s against tree.
At three clients it won two of seven write medians against tree.
SQLite led write p50 in all paired rounds at both client counts.
The view still finished every SQLite-paired workload earlier
and led every paired write p99. These results leave the queue
view experimental.

[Summary and paired differences](summary.json) · [Raw results and source](raw-results.tar.gz)

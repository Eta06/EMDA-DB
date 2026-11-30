# Gathered writes and pending-map cleanup with one-inode KV

This experiment applies two changes from the earlier
[two-file queue screen](../2026-11-30-kv-pi-queue-screen/README.md)
to the one-inode boundary. Gather combines writes of at most
8 KiB into a consecutive buffer before issuing the write. Clear
retires the whole pending map after publication if no later
writes are already queued. It drops the retired map outside
the lock. Both combines those two changes. The prior mode uses
the earlier one-inode executable. The other EMDA modes share
the new executable and format.

Pi 5 NVMe ext4 used CPUs 0–1, five rotated rounds at each
client count, and 1,000 distinct writes per client with
immediate readback. SQLite 3.54.1 was embedded with WAL/FULL,
the same pinned binary and the 15-second busy timeout.
The variants preserve the same preallocated log boundary,
synchronization and acknowledgement conditions. All 60 cases
reopened and verified 570,000 exact pairs. Warnings-denied
all-target Clippy and 92 storage and transaction checks passed.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 462.46 / 485.13 / 539.72 | 1.30 / 1.61 / 3.63 | 477.56 | 6,282 | 0.050 | 3.47 |
| 3 | inline | 463.74 / 494.05 / 536.28 | 1.33 / 2.07 / 3.54 | 473.27 | 6,339 | 0.052 | 3.48 |
| 3 | gather | 466.44 / 497.91 / 569.53 | 1.33 / 2.13 / 4.20 | 482.22 | 6,221 | 0.054 | 3.53 |
| 3 | clear | 462.96 / 496.61 / 636.24 | 1.37 / 2.19 / 3.83 | 476.39 | 6,297 | 0.053 | 3.47 |
| 3 | both | 463.83 / 490.81 / 628.28 | 1.35 / 1.93 / 3.69 | 473.11 | 6,341 | 0.052 | 3.52 |
| 3 | sqlite | 466.78 / 1193.96 / 1296.59 | 4.33 / 7.63 / 12.37 | 2,195.38 | 1,367 | 0.104 | 5.06 |
| 16 | prior | 533.04 / 605.87 / 657.72 | 1.41 / 10.93 / 29.52 | 547.27 | 29,236 | 0.178 | 6.72 |
| 16 | inline | 526.61 / 580.96 / 654.15 | 1.30 / 8.57 / 26.13 | 545.99 | 29,304 | 0.177 | 6.75 |
| 16 | gather | 531.72 / 608.31 / 678.89 | 1.31 / 7.05 / 26.54 | 545.78 | 29,316 | 0.175 | 7.17 |
| 16 | clear | 535.59 / 609.05 / 666.31 | 1.33 / 3.41 / 21.39 | 559.63 | 28,590 | 0.173 | 7.59 |
| 16 | both | 532.52 / 605.54 / 684.07 | 1.35 / 3.54 / 21.91 | 540.00 | 29,630 | 0.173 | 7.16 |
| 16 | sqlite | 460.31 / 1112.14 / 1210.52 | 4.35 / 7.00 / 9.43 | 9,802.40 | 1,632 | 0.512 | 10.14 |

| Clients | Mode | Reference | Write p50 wins | Write p99 wins | Completion wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | gather | prior | 2/5 | 4/5 | 2/5 |
| 3 | gather | inline | 3/5 | 2/5 | 2/5 |
| 3 | gather | sqlite | 1/5 | 5/5 | 5/5 |
| 3 | clear | prior | 3/5 | 2/5 | 2/5 |
| 3 | clear | inline | 4/5 | 2/5 | 3/5 |
| 3 | clear | sqlite | 3/5 | 5/5 | 5/5 |
| 3 | both | prior | 2/5 | 4/5 | 3/5 |
| 3 | both | inline | 2/5 | 4/5 | 2/5 |
| 3 | both | sqlite | 3/5 | 5/5 | 5/5 |
| 16 | gather | prior | 2/5 | 3/5 | 3/5 |
| 16 | gather | inline | 1/5 | 3/5 | 1/5 |
| 16 | gather | sqlite | 0/5 | 5/5 | 5/5 |
| 16 | clear | prior | 2/5 | 1/5 | 2/5 |
| 16 | clear | inline | 1/5 | 1/5 | 1/5 |
| 16 | clear | sqlite | 0/5 | 5/5 | 5/5 |
| 16 | both | prior | 3/5 | 2/5 | 3/5 |
| 16 | both | inline | 3/5 | 2/5 | 2/5 |
| 16 | both | sqlite | 0/5 | 5/5 | 5/5 |

The earlier two-file results did not repeat under the one-inode
sync path. At sixteen clients the combined mode had a pooled write
p50 of 532.52 µs and p99 of 684.07 µs, versus 526.61 and 654.15 µs
for the same-binary inline control. Its median wall time was 540.0
ms versus 546.0 ms. It won three of five paired medians against
the control. SQLite led every sixteen-client median. At three
clients, clear led four of five medians against the inline control
and had a higher pooled p99. The mixed evidence does not support
adopting this pair of changes for the one-inode candidate.

[Summary and paired differences](summary.json) · [Raw results and source](raw-results.tar.gz)

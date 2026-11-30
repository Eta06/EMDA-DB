# Let the final admission lead a full collecting KV group

While a group is still collecting small writes, the final
admission can take leadership directly. The earlier collector
checks the transfer generation and returns to waiting. A
group already flushing cannot transfer. FIFO append, the
independent log and commit-boundary syncs, and index
publication still precede acknowledgment. Tree and handoff
share one binary.

AtlasServer ran embedded operations on x86-64 ext4 with
CPUs 0–1. Five rotations at three and sixteen clients each
wrote 1,000 keys per client with immediate readback. SQLite
3.54.1 used WAL/FULL and a fifteen-second busy timeout.
All 30 timed cases verified 285,000 exact reopened pairs.
Warnings-denied all-target Clippy and 56 checks passed,
including waiter error handling and read-set isolation.

Two untimed checks verified another 19,000 pairs. They counted
994 transfers at three clients and 720 at sixteen. Reopen
coordinators recorded zero. The counter was disabled in the
timed cases. CPU and RSS cover setup through verification.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | tree | 533.33 / 684.76 / 1085.34 | 3.36 / 6.81 / 13.81 | 566.47 | 5,296 | 0.145 | 4.18 |
| 3 | handoff | 514.67 / 679.97 / 1190.76 | 3.27 / 6.86 / 13.60 | 545.02 | 5,504 | 0.150 | 4.17 |
| 3 | sqlite | 382.91 / 1005.82 / 1538.42 | 7.72 / 10.93 / 19.91 | 1,760.80 | 1,704 | 0.223 | 5.70 |
| 16 | tree | 701.38 / 1432.87 / 1819.64 | 1.48 / 6.42 / 21.86 | 842.40 | 18,993 | 0.393 | 7.99 |
| 16 | handoff | 678.66 / 1390.83 / 1681.27 | 1.45 / 5.82 / 18.05 | 758.37 | 21,098 | 0.382 | 8.13 |
| 16 | sqlite | 375.88 / 1113.10 / 1834.70 | 8.01 / 12.43 / 26.59 | 8,751.89 | 1,828 | 1.207 | 10.76 |

| Clients | Handoff against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | tree | 4/5 | 2/5 | 3/5 | -25.81 |
| 3 | sqlite | 0/5 | 3/5 | 5/5 | +129.07 |
| 16 | tree | 3/5 | 3/5 | 4/5 | -15.67 |
| 16 | sqlite | 0/5 | 3/5 | 5/5 | +276.26 |

Handoff lowered the paired write median by 25.81 µs at three
clients and 15.67 µs at sixteen. Three-client pooled write
p99 rose from 1,085 to 1,191 µs against tree. At sixteen
clients, pooled p99 fell from 1,820 to 1,681 µs, and median
completion moved from 842 to 758 ms. SQLite retained every
paired write median. EMDA retained every paired completion
win. This is an experimental scheduler change with a
separate repeat on native Pi storage.

Two focused tests forced a transfer and paused the new leader's
sync. Both writers stayed pending and reads kept seeing the
old state. Success made the two values visible and verified
them after reopen. Injected errors before and after the sync
returned errors to both writers and disabled later access on
the open instance. The nine-test wake suite passed, and the
two focused tests passed in twenty additional repetitions.
[Fault checks and source patch](fault-checks.tar.gz)

[Summary and paired deltas](summary.json) · [Raw samples and source](raw-results.tar.gz)

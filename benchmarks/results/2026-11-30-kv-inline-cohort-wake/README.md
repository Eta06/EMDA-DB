# Grouped futex wakes for one-inode durable KV

The prototype gives a bounded set of pending small writes a shared
futex generation. New admissions get a different generation after a
batch detaches. A wake can include remaining entries from an earlier
admission set when the queue exceeds one batch. Each request still
checks its own completion flag. Normal completion signals each
relevant generation once, after durable synchronization and index
publication. Error and leadership wake paths retain bounded rechecks.

Nine rotations on Pi 5 NVMe ext4 used CPUs 0–1 and sixteen
clients. Each client durably wrote and immediately read 1,000 keys.
Both EMDA modes use the same one-inode executable. SQLite is
the pinned embedded 3.54.1 build with WAL/FULL and a 15-second
busy timeout. All 27 cases verified 432,000 exact pairs on reopen.
Warnings-denied all-target Clippy and 92 storage and transaction
tests passed across the settings.

| Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| inline | 557.31 / 1320.70 / 1898.94 | 1.30 / 8.37 / 26.56 | 739.79 | 21,628 | 0.179 | 7.12 |
| cohort | 555.05 / 1385.87 / 8843.48 | 1.30 / 1.89 / 2.85 | 734.38 | 21,787 | 0.160 | 6.72 |
| sqlite | 473.83 / 1365.00 / 2417.88 | 4.44 / 7.04 / 9.85 | 12,133.29 | 1,319 | 0.508 | 10.14 |

| Cohort against | Write p50 wins | Write p99 wins | Read p95 wins | Completion wins |
| --- | ---: | ---: | ---: | ---: |
| inline | 5/9 | 3/9 | 9/9 | 5/9 |
| sqlite | 0/9 | 8/9 | 9/9 | 9/9 |

Grouped wakes reduced read p95 and matched the control's completion
in this rotation. The paired write p50 advantage was 3.85 µs, with
five wins out of nine. The pooled write p99 increased from 1.90 to
8.84 ms. One cohort round and a separate inline round had write p99s
above 32 ms. Every result stays in the pool. The cause of those rounds
was not isolated. The candidate has insufficient evidence for adoption.
SQLite retained the write median lead in every round.

Separate syscall tracing verified 1,536 additional reopened pairs.
It observed 165 cohort wake calls, of which 158 woke several threads.
The largest woke 15 threads. The control had zero calls using the
cohort wake width. The traces are outside the timed matrix.

[Summary and paired deltas](summary.json) · [Raw results](raw-results.tar.gz) ·
[Raw syscall traces](raw-syscalls.tar.gz)

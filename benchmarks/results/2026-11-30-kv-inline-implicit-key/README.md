# Isolated single pending-key allocation trial

This variant derives the key range for each ordinary mutation from
its encoded record, which stays available after moving the index key.
It removes one allocation and keeps the existing heap record buffer
and batch pending-key vector. The prior binary is the earlier
one-inode prototype. Inline and implicit use the same new executable
and sync path. The [broader allocation trial](../2026-11-30-kv-inline-small-allocations/README.md)
had a wider queue entry for an optional inline record buffer.

Nine rotated rounds per client count used Pi 5 NVMe ext4 and CPUs
0–1. SQLite 3.54.1 used WAL/FULL and the 15-second busy timeout.
Each client wrote 1,000 distinct keys and immediately read them.
The 72 cases verified 684,000 exact reopened pairs. Warnings-denied
all-target Clippy and 93 tests passed. A deterministic test blocked
two successively queued commits to the same key and verified that
publication of the first did not remove the second pending mutation.
The initial compile exposed a duplicate test helper. The successful
run reused the existing helper and retains the initial log.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 464.35 / 493.20 / 535.04 | 1.37 / 2.06 / 2.61 | 467.62 | 6,415 | 0.050 | 3.48 |
| 3 | inline | 466.67 / 487.67 / 509.87 | 1.35 / 2.06 / 2.85 | 474.95 | 6,316 | 0.053 | 3.47 |
| 3 | implicit | 464.37 / 494.41 / 529.48 | 1.37 / 2.11 / 3.67 | 472.01 | 6,356 | 0.050 | 3.48 |
| 3 | sqlite | 473.28 / 1189.07 / 1370.05 | 4.37 / 7.30 / 11.56 | 2,228.40 | 1,346 | 0.101 | 5.06 |
| 16 | prior | 537.04 / 612.87 / 726.89 | 1.39 / 5.56 / 27.59 | 551.66 | 29,003 | 0.180 | 7.17 |
| 16 | inline | 539.87 / 616.96 / 669.79 | 1.39 / 7.52 / 30.17 | 545.95 | 29,307 | 0.177 | 7.17 |
| 16 | implicit | 534.63 / 599.94 / 658.59 | 1.33 / 4.59 / 26.32 | 546.59 | 29,273 | 0.175 | 7.17 |
| 16 | sqlite | 460.89 / 1113.83 / 1202.96 | 4.33 / 6.76 / 8.61 | 9,931.52 | 1,611 | 0.498 | 10.14 |

| Clients | Implicit against | Write p50 wins | Write p99 wins | Completion wins | Median paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 5/9 | 2/9 | 4/9 | -1.22 |
| 3 | inline | 5/9 | 3/9 | 4/9 | -1.20 |
| 3 | sqlite | 5/9 | 9/9 | 9/9 | -2.48 |
| 16 | prior | 5/9 | 6/9 | 5/9 | -0.13 |
| 16 | inline | 4/9 | 7/9 | 6/9 | +0.37 |
| 16 | sqlite | 0/9 | 9/9 | 9/9 | +70.52 |

The three-client paired write median lead against the prior binary
was 1.22 µs with five wins. The paired sixteen-client median was
within 0.4 µs of both EMDA controls. SQLite led every sixteen-client
write median. This does not establish a stable advantage for the
allocation change. The [rollback comparison](../2026-11-30-kv-single-inode-rollback/README.md)
also disqualifies the one-inode format for the independent-witness
preallocated mode. Treat these as allocation diagnostics.

[Summary and paired differences](summary.json) · [Raw samples and source](raw-results.tar.gz)

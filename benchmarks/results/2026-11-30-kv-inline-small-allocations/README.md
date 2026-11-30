# Small record allocations in one-inode durable KV

This Pi 5 NVMe ext4 experiment uses the one-inode KV prototype
on CPUs 0–1. The prior mode is the preceding one-inode executable.
The remaining EMDA modes share one executable with a larger queue
entry layout that can hold encoded bytes inline.

- Heap retains both allocations for small records in the new executable.
- Implicit derives the single pending key from the encoded record and
  removes the one-entry allocation for its key range.
- Inline-buffer encodes records of at most 128 bytes directly in the
  queue entry and keeps separate pending-key tracking.
- Both enables both changes.

The original record format, admission bounds, recovery and
synchronization gate are unchanged. Larger records and atomic
batches retain heap storage. SQLite 3.54.1 uses WAL/FULL, the
pinned embedded binary and a 15-second busy timeout. Five rotated
rounds at three and sixteen clients wrote 1,000 distinct keys per
client with immediate readback. All 60 cases reopened and verified
570,000 exact pairs. Warnings-denied all-target Clippy and 93 storage
and transaction checks passed, including a test just below, at and
above the inline size threshold.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 462.00 / 484.52 / 545.57 | 1.33 / 1.61 / 2.98 | 474.73 | 6,319 | 0.051 | 3.47 |
| 3 | heap | 466.54 / 491.89 / 609.15 | 1.35 / 2.09 / 3.59 | 477.86 | 6,278 | 0.056 | 3.47 |
| 3 | implicit | 471.61 / 496.70 / 525.37 | 1.43 / 2.17 / 3.81 | 477.33 | 6,285 | 0.053 | 3.47 |
| 3 | inline-buffer | 471.41 / 496.09 / 544.13 | 1.44 / 2.17 / 2.70 | 480.34 | 6,246 | 0.051 | 3.45 |
| 3 | both | 463.22 / 487.44 / 546.52 | 1.31 / 1.81 / 3.44 | 470.39 | 6,378 | 0.052 | 3.47 |
| 3 | sqlite | 463.61 / 1141.13 / 1269.52 | 4.33 / 6.59 / 13.44 | 2,197.02 | 1,365 | 0.105 | 5.06 |
| 16 | prior | 539.22 / 611.39 / 686.00 | 1.39 / 4.93 / 28.63 | 557.80 | 28,684 | 0.178 | 7.17 |
| 16 | heap | 531.31 / 590.66 / 649.05 | 1.33 / 7.87 / 26.63 | 542.13 | 29,513 | 0.179 | 7.17 |
| 16 | implicit | 528.59 / 580.91 / 620.55 | 1.30 / 3.85 / 25.35 | 541.49 | 29,548 | 0.174 | 7.17 |
| 16 | inline-buffer | 535.59 / 611.53 / 704.65 | 1.35 / 4.44 / 27.15 | 548.10 | 29,192 | 0.175 | 6.69 |
| 16 | both | 527.39 / 583.98 / 629.29 | 1.28 / 3.19 / 18.61 | 541.83 | 29,529 | 0.171 | 6.73 |
| 16 | sqlite | 458.28 / 1110.28 / 1211.53 | 4.30 / 6.68 / 9.44 | 10,025.54 | 1,596 | 0.495 | 10.14 |

| Clients | Mode | Reference | Write p50 wins | Write p99 wins | Completion wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | implicit | prior | 1/5 | 2/5 | 2/5 |
| 3 | implicit | heap | 1/5 | 4/5 | 2/5 |
| 3 | implicit | sqlite | 1/5 | 5/5 | 5/5 |
| 3 | both | prior | 2/5 | 3/5 | 3/5 |
| 3 | both | heap | 3/5 | 3/5 | 2/5 |
| 3 | both | sqlite | 3/5 | 5/5 | 5/5 |
| 16 | implicit | prior | 4/5 | 4/5 | 4/5 |
| 16 | implicit | heap | 3/5 | 2/5 | 4/5 |
| 16 | implicit | sqlite | 0/5 | 5/5 | 5/5 |
| 16 | both | prior | 3/5 | 3/5 | 4/5 |
| 16 | both | heap | 4/5 | 3/5 | 4/5 |
| 16 | both | sqlite | 0/5 | 5/5 | 5/5 |

The combined mode lowered the pooled sixteen-client median from
539.22 to 527.39 µs and won three of five paired rounds against
the prior binary. SQLite led the sixteen-client median in every
round. The combined mode was near SQLite with three clients and
won only two of five paired medians against the prior EMDA build.
Implicit pending-key tracking produced the lowest pooled EMDA
sixteen-client p99 and won four of five write medians against the
prior binary at that concurrency. The wider entry in all new modes
obscures that change's independent effect. This trial does not
support adopting the wider entry layout.

[Summary and paired differences](summary.json) · [Raw results and source](raw-results.tar.gz)

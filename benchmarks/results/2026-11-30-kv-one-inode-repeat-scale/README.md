# One-inode KV repeat and scaling on Pi 5

The [one-inode boundary prototype](../2026-11-30-kv-one-inode/README.md)
was run on the same Pi 5 NVMe ext4 filesystem with CPUs 0–1. The
parallel and inline modes use the same executable and differ only
in commit boundary placement and synchronization. Inline waits for
the actual data sync before acknowledging. Embedded SQLite uses
the same pinned 3.54.1 binary, WAL/FULL and a 15-second busy timeout.
Reported CPU and peak RSS cover the process through reopen verification.

## Three clients

The 21 rotated rounds included an inline variant with the
[early leader return](../2026-11-30-kv-completion-cleanup/README.md).
Each client wrote and immediately read 1,000 distinct keys. The 84
cases verified 252,000 exact key-value pairs after reopening.

| Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Parallel EMDA | 487.78 / 522.67 / 564.67 | 1.52 / 2.39 / 3.04 | 496.05 | 6,048 | 0.066 | 3.52 |
| Inline EMDA | 462.94 / 488.55 / 510.22 | 1.35 / 1.93 / 2.37 | 470.15 | 6,381 | 0.050 | 3.47 |
| Inline with early leader return | 466.13 / 496.76 / 535.91 | 1.35 / 2.11 / 3.80 | 473.16 | 6,340 | 0.051 | 3.48 |
| SQLite | 467.56 / 1,194.15 / 1,274.02 | 4.43 / 7.52 / 11.02 | 2,201.16 | 1,363 | 0.099 | 5.06 |

Inline led the parallel write median in all 21 rounds, by 24.07 µs
at the median paired difference. It led SQLite's median in 13 of 21
rounds, with a median paired difference of 3.43 µs. The previous
rotation led in eight of fifteen with a 0.41 µs median paired
difference. The results establish a repeatable improvement over
EMDA's parallel implementation. The lead over SQLite is small and
varies by round. Inline led SQLite in p99 and completion in all
21 rounds. The early return led inline write p50 in seven rounds
and its p99 in five.

[Repeat summary and paired differences](repeat-summary.json)

## Sixteen clients at scale

The 262,144-key mixed case writes and immediately reads each key.
The 4,096,000-key batch case writes 256 atomic batches of 1,000 keys
per client. Three rotations ran each case. The mixed cell compares
EMDA modes. The batch cell also includes the pinned embedded SQLite
control. All 15 cases checked 38,436,864 exact pairs after reopen.

| Workload | Mode | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (s) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Mixed 262,144 | Parallel EMDA | 0.562 / 0.644 / 0.963 | 1.56 / 18.46 / 37.74 | 9.723 | 26,961 | 3.524 | 36.95 |
| Mixed 262,144 | Inline EMDA | 0.533 / 0.596 / 0.975 | 1.43 / 6.39 / 26.46 | 9.142 | 28,674 | 2.980 | 36.56 |
| Batch 4,096,000 | Parallel EMDA | 25.012 / 29.258 / 32.821 | — | 6.397 | 640,308 | 11.463 | 380.73 |
| Batch 4,096,000 | Inline EMDA | 24.939 / 29.335 / 32.611 | — | 6.133 | 667,836 | 11.370 | 389.42 |
| Batch 4,096,000 | SQLite | 2.780 / 7.586 / 107.281 | — | 12.642 | 324,006 | 7.303 | 13.89 |

Inline won all three mixed write medians and completion windows
against parallel EMDA. Pooled mixed write p99 rose by 11.63 µs.
In the batch fixture, inline finished before SQLite all three
times. SQLite led the write median all three times and used
significantly less memory. Inline peak RSS also rose against parallel
EMDA. The earlier [matched scale report](../2026-11-29-kv-batch-scale/README.md)
has LMDB and Redis results under their own embedded and local TCP
conditions. Physical power loss for the inline layout remains open.

[Scale summary and paired differences](scale-summary.json) ·
[Raw results and verification scripts](raw-results.tar.gz)

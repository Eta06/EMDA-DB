# Latency cost of writing the boundary after the log sync

The [block-replay experiment](../2026-11-29-kv-preallocated-block-replay/README.md)
reproduced a cut where the parallel path's boundary could persist
before its log record and prevent reopen. The ordered prototype waits
for the log data sync before writing the independent boundary. It
still requires the boundary data sync before publishing the index
or acknowledging a write. The worker starts either before or after
index preparation. This report measures those choices on Pi 5 NVMe
ext4, using CPUs 0–1 and the same release binary. The initialized
reserve is 2 MiB and the ceiling is 8 MiB in every mode.

The rotation verifies 1,500,480 exact key/value pairs across 297
reopened runs. It covers mixed writes followed by reads, atomic
1,000-key batches and one request per client. This is a same-engine
comparison. The [stable-competitor report](../2026-11-29-preallocated-ready-wake/README.md)
gives the distinct embedded and Redis TCP results.

| Workload | Clients | Mode | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Mixed | 1 | parallel | 0.476 / 0.549 / 0.669 | 485.391 | 2,060 | 38.7 | 3.08 |
| Mixed | 1 | ordered-late | 0.868 / 1.002 / 1.131 | 877.691 | 1,139 | 44.9 | 3.09 |
| Mixed | 1 | ordered-early | 0.868 / 1.043 / 1.132 | 876.085 | 1,141 | 45.8 | 3.09 |
| Mixed | 3 | parallel | 0.486 / 0.611 / 0.695 | 490.635 | 6,115 | 66.7 | 3.84 |
| Mixed | 3 | ordered-late | 0.883 / 1.064 / 1.182 | 896.727 | 3,345 | 70.4 | 3.84 |
| Mixed | 3 | ordered-early | 0.884 / 1.113 / 1.297 | 892.025 | 3,363 | 68.9 | 3.70 |
| Mixed | 16 | parallel | 0.580 / 0.780 / 1.323 | 583.665 | 27,413 | 214.3 | 9.03 |
| Mixed | 16 | ordered-late | 0.986 / 1.252 / 2.384 | 1025.166 | 15,607 | 262.2 | 9.12 |
| Mixed | 16 | ordered-early | 0.986 / 1.283 / 2.424 | 996.813 | 16,051 | 213.7 | 9.08 |
| Batch | 16 | parallel | 17.823 / 28.253 / 29.545 | 20.798 | 769,312 | 41.2 | 10.23 |
| Batch | 16 | ordered-late | 18.575 / 22.023 / 29.514 | 21.840 | 732,591 | 41.2 | 10.30 |
| Batch | 16 | ordered-early | 17.245 / 25.486 / 27.692 | 20.318 | 787,463 | 41.3 | 10.26 |

At 16 mixed clients the ordered-early variant added 406 µs to
the write median and about 71% to the request window, with nearly
the same CPU time. Starting the log worker early left the median
unchanged at the reported precision and shortened the ordered window
2.8%. The 16-client atomic batch window measured 20.320 ms ordered
early and 20.798 ms in parallel. Its p95 rose with ordering in this
matrix while its p99 decreased. Setup and reopen are included in
process CPU and peak RSS.

The ordered prototype restores immediate reopen in the replayed cut.
It remains experimental. The latency cost does not support replacing
the parallel path as a speed improvement. [All measured cells](summary.json)
include reads, single requests and other batch sizes by concurrency.
To reproduce, apply the archived overlays to `9e9ee0c5`, then build
the release example on Linux using the pinned harness dependencies.
The [raw archive](raw-results.tar.gz) includes the order generator,
fully generated sources, runner, samples and fingerprints.

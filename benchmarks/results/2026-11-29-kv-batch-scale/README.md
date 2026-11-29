# Durable KV batch scaling to 4.096 million keys

Two rotated rounds per case ran on Pi 5 NVMe ext4. Embedded
EMDA, SQLite and LMDB shared CPUs 0–1. Redis ran over loopback
TCP on CPUs 2–3, with client and server resource metrics shown
separately. The pinned versions were SQLite 3.54.1 with WAL/FULL,
LMDB 1.0.2 with data and metadata sync, and Redis 8.12.0 with AOF
`appendfsync=always`. Both EMDA binaries used the experimental
preallocated store. Growth beyond the 2 MiB initial reserve was
part of the timed window.

Each write request was one atomic 1,000-key batch. Across 40
cases and two sizes per client count, reopen or Redis restart
verified 60,800,000 exact key/value pairs. The candidate is
`297307e6` and the same starting reserve was used throughout.
[The regular matrix and first tier](../2026-11-29-kv-selective-matched/README.md)
cover the candidate's latency results and recovery checks.

## Batch with 64 requests per client

20 cases verified 12,160,000 exact key/value pairs after reopening.

| Clients | Keys per case | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 192,000 | EMDA control | 5.396 / 6.940 / 8.649 | 0.348 | 552,056 | 0.455 | 30.63 | — |
| 3 | 192,000 | EMDA candidate | 6.387 / 12.645 / 14.465 | 0.453 | 424,102 | 0.507 | 31.30 | — |
| 3 | 192,000 | SQLite | 2.685 / 7.643 / 233.422 | 0.673 | 285,488 | 0.332 | 6.05 | — |
| 3 | 192,000 | LMDB | 8.343 / 15.283 / 21.121 | 0.569 | 337,725 | 0.421 | 43.21 | — |
| 3 | 192,000 | Redis TCP client | 8.925 / 14.347 / 16.108 | 0.638 | 301,161 | 1.568 | 36.69 | 0.230 / 50.16 |
| 16 | 1,024,000 | EMDA control | 23.416 / 26.801 / 28.362 | 1.473 | 695,038 | 2.666 | 167.55 | — |
| 16 | 1,024,000 | EMDA candidate | 24.451 / 35.940 / 41.929 | 1.649 | 620,921 | 2.715 | 157.16 | — |
| 16 | 1,024,000 | SQLite | 2.762 / 5.678 / 1133.702 | 3.308 | 309,515 | 1.844 | 9.18 | — |
| 16 | 1,024,000 | LMDB | 49.954 / 103.319 / 145.034 | 3.320 | 308,456 | 2.148 | 162.74 | — |
| 16 | 1,024,000 | Redis TCP client | 51.631 / 104.408 / 130.408 | 3.703 | 276,550 | 7.186 | 51.73 | 1.978 / 154.13 |

## Batch with 256 requests per client

20 cases verified 48,640,000 exact key/value pairs after reopening.

| Clients | Keys per case | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 768,000 | EMDA control | 5.593 / 7.627 / 9.259 | 1.494 | 514,227 | 1.974 | 149.45 | — |
| 3 | 768,000 | EMDA candidate | 5.577 / 8.617 / 11.419 | 1.523 | 504,296 | 1.947 | 140.86 | — |
| 3 | 768,000 | SQLite | 2.604 / 3.624 / 13.685 | 2.232 | 344,034 | 1.282 | 6.12 | — |
| 3 | 768,000 | LMDB | 8.892 / 20.756 / 22.770 | 2.497 | 307,547 | 1.607 | 118.33 | — |
| 3 | 768,000 | Redis TCP client | 9.662 / 16.735 / 25.964 | 2.765 | 277,743 | 5.142 | 36.68 | 0.993 / 124.08 |
| 16 | 4,096,000 | EMDA control | 24.174 / 31.821 / 38.049 | 6.283 | 651,925 | 11.333 | 660.81 | — |
| 16 | 4,096,000 | EMDA candidate | 24.873 / 33.336 / 39.575 | 6.458 | 634,231 | 11.798 | 634.21 | — |
| 16 | 4,096,000 | SQLite | 2.769 / 8.881 / 333.108 | 12.583 | 325,516 | 7.347 | 17.52 | — |
| 16 | 4,096,000 | LMDB | 50.438 / 111.535 / 163.987 | 13.779 | 297,259 | 8.819 | 594.24 | — |
| 16 | 4,096,000 | Redis TCP client | 53.260 / 102.737 / 152.393 | 15.033 | 272,467 | 27.803 | 51.79 | 10.092 / 533.60 |

At 16 clients, the largest fixture grew 4× to 4,096,000 keys.
The EMDA control's throughput fell 6.2% and the candidate's
rose 2.1% from the previous tier. Their median completion
windows were 6.283 and 6.458 seconds. SQLite took 12.583
seconds, LMDB 13.779 and Redis 15.033. SQLite led in request
p50 while its p99 was 333 ms versus 40 ms for the EMDA
candidate. The candidate had the lowest p99 among the
three competitors at this tier.

For the largest fixture, the candidate process reached
634.21 MiB peak RSS, compared with 660.81 MiB for the EMDA
control, 594.24 MiB for LMDB and 17.52 MiB for SQLite. The
Redis client reached 51.79 MiB, with 533.60 MiB for the server.
Process CPU and RSS include setup and verification. Redis server
CPU covers the timed window.

[Summary](summary.json) contains all measured cells and binary
fingerprints. The [raw archive](raw-results.tar.gz) includes
the complete batch-tier data and the scale invocation. Separate
mixed workload tiers are still in progress. Physical NVMe
power-cut qualification remains open.

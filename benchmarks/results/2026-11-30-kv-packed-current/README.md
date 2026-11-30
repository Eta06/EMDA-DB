# Packed short index keys with contiguous batch recovery

The candidate adds [packed inline keys](../2026-11-30-kv-inline-key-word/README.md)
and compact value locations to the engine at `46e95ba1`.
Both modes use the same record encoding and independently
synchronized preallocated boundary. AtlasServer x86-64 ext4
ran both Store paths on CPUs 0–1. **All 72 cases verified
49,552,000 exact pairs**. Warnings-denied all-target Clippy
and 53 tests passed.

The control and candidate were also built separately for a
compatibility check. Both opened each other's standard and
preallocated logs. The checks covered inserts, deletes, zero
suffixes, empty values, 1,024-byte keys and values spanning the
recovery buffer. Both opened standard stores using checkpoints
from either build and replayed the appended tail. All 12 exact
verification passes succeeded.

At 4,096,000 keys, preallocated throughput rose from 590,943 to
834,481 keys/s. Peak RSS fell from 710.78 to 349.46 MiB. Median
reopen and full verification fell from 6.626 to 4.734 s.
The candidate led all three batch p50, p99, completion, CPU,
RSS and reopen pairs on both Store paths. At sixteen clients
in the preallocated mixed fixture, pooled p50 fell from
653.46 to 625.74 µs. At three clients it rose from 516.58
to 535.16 µs and pooled write p99 also rose.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Write window (ms) | Keys/s | CPU (s) | Peak RSS before reopen / total (MiB) | Reopen and verify (ms) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 0.879 / 1.232 / 2.094 | 4.41 / 11.87 / 27.96 | 925.31 | 1,081 | 0.082 | 3.35 / 3.55 | 1.76 |
| standard-mixed | 1 | candidate | 0.893 / 1.262 / 2.111 | 4.51 / 11.98 / 19.21 | 935.20 | 1,069 | 0.078 | 3.34 / 3.50 | 1.08 |
| standard-mixed | 3 | control | 1.013 / 1.293 / 1.756 | 4.38 / 10.42 / 14.89 | 1,050.03 | 2,857 | 0.154 | 3.89 / 4.26 | 3.01 |
| standard-mixed | 3 | candidate | 1.013 / 1.341 / 1.854 | 4.30 / 10.13 / 14.89 | 1,053.00 | 2,849 | 0.154 | 3.73 / 3.97 | 3.25 |
| standard-mixed | 16 | control | 1.166 / 2.324 / 2.902 | 1.89 / 7.21 / 15.10 | 1,330.41 | 12,026 | 0.409 | 7.05 / 9.18 | 21.61 |
| standard-mixed | 16 | candidate | 1.112 / 2.216 / 2.814 | 1.53 / 6.01 / 12.80 | 1,308.73 | 12,226 | 0.374 | 6.38 / 7.82 | 16.33 |
| standard-batch-4m | 16 | control | 26.839 / 38.384 / 44.611 | — | 6,896.40 | 593,933 | 13.956 | 509.30 / 693.17 | 6,027.08 |
| standard-batch-4m | 16 | candidate | 20.071 / 30.192 / 35.397 | — | 5,181.73 | 790,469 | 11.177 | 321.75 / 356.38 | 4,785.93 |
| preallocated-mixed | 1 | control | 0.480 / 0.717 / 0.981 | 3.94 / 12.21 / 20.23 | 506.19 | 1,976 | 0.086 | 3.46 / 3.66 | 3.77 |
| preallocated-mixed | 1 | candidate | 0.490 / 0.768 / 1.045 | 4.19 / 14.13 / 19.86 | 490.68 | 2,038 | 0.096 | 3.39 / 3.54 | 4.13 |
| preallocated-mixed | 3 | control | 0.517 / 0.648 / 0.819 | 3.26 / 6.45 / 13.68 | 541.68 | 5,538 | 0.139 | 3.90 / 4.39 | 5.14 |
| preallocated-mixed | 3 | candidate | 0.535 / 0.751 / 1.034 | 3.28 / 6.76 / 15.50 | 537.96 | 5,577 | 0.136 | 3.75 / 3.98 | 4.70 |
| preallocated-mixed | 16 | control | 0.653 / 1.314 / 1.639 | 1.52 / 6.48 / 21.85 | 724.65 | 22,079 | 0.364 | 7.91 / 9.54 | 21.22 |
| preallocated-mixed | 16 | candidate | 0.626 / 1.241 / 1.543 | 1.27 / 5.58 / 18.17 | 676.28 | 23,659 | 0.328 | 7.16 / 8.07 | 18.46 |
| preallocated-batch-4m | 16 | control | 26.542 / 35.423 / 41.122 | — | 6,931.30 | 590,943 | 14.623 | 509.79 / 710.78 | 6,626.02 |
| preallocated-batch-4m | 16 | candidate | 18.923 / 25.723 / 32.634 | — | 4,908.44 | 834,481 | 10.487 | 323.22 / 349.46 | 4,734.19 |

| Workload | Clients | Candidate p50 wins | Candidate p99 wins | Write completion wins | Reopen verification wins | Paired reopen change (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | 1/5 | 2/5 | 2/5 | 4/5 | -0.91 |
| standard-mixed | 3 | 3/5 | 2/5 | 1/5 | 1/5 | +0.22 |
| standard-mixed | 16 | 3/5 | 3/5 | 3/5 | 5/5 | -6.52 |
| standard-batch-4m | 16 | 3/3 | 3/3 | 3/3 | 3/3 | -970.82 |
| preallocated-mixed | 1 | 2/5 | 3/5 | 2/5 | 1/5 | +0.41 |
| preallocated-mixed | 3 | 1/5 | 2/5 | 1/5 | 5/5 | -0.49 |
| preallocated-mixed | 16 | 3/5 | 5/5 | 4/5 | 5/5 | -1.67 |
| preallocated-batch-4m | 16 | 3/3 | 3/3 | 3/3 | 3/3 | -1,876.59 |

CPU and peak RSS cover setup through verification.
[Verified results](atlas-summary.json) ·
[Exact cases, test log and source provenance](raw-atlas.tar.gz).

## Pinned scale comparison on Pi 5

Both EMDA builds used preallocated Store on Pi 5 NVMe ext4.
SQLite 3.54.1 used WAL/FULL and a 15-second busy timeout;
LMDB 1.0.2 synchronized data and metadata; Redis 8.12.0 used
AOF with `appendfsync always` over loopback TCP. Embedded
engines and clients used CPUs 0–1, and Redis server used CPUs
2–3. The packed build passed warnings-denied all-target Clippy
and 50 tests on ARM64.

Sixteen clients wrote 4,096,000 keys per case in 1,000-key
atomic batches. All **15 cases verified 61,440,000 exact
pairs** on reopen or Redis restart. The packed candidate
reached 779,638 keys/s versus 661,771 for current EMDA and
reduced peak process RSS from 693.22 to 371.86 MiB. Median
CPU fell from 10.739 to 9.193 s. Median reopen and full
verification fell from 4.535 to 4.006 s. Against current
EMDA it led all three paired write p50, p99, completion,
CPU and RSS measurements. It led every competitor completion
and p99 comparison. SQLite led every paired batch median.
The candidate remains experimental while the pinned single-key
and permuted-key matches run.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | EMDA control | 23.686 / 31.544 / 38.642 | 6.189 | 661,771 | 10.739 | 693.22 | — |
| 16 | SQLite | 2.789 / 8.290 / 108.311 | 12.860 | 318,515 | 7.444 | 12.91 | — |
| 16 | LMDB | 50.551 / 109.110 / 156.385 | 13.740 | 298,098 | 8.935 | 604.14 | — |
| 16 | Redis TCP client | 53.915 / 103.408 / 143.220 | 15.063 | 271,921 | 28.084 | 51.70 | 10.302 / 534.47 |
| 16 | EMDA candidate | 20.030 / 26.138 / 31.138 | 5.254 | 779,638 | 9.193 | 371.86 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 16 | SQLite | 0/3 | 3/3 | 3/3 | +17,193.51 | -7,616.84 |
| 16 | LMDB | 3/3 | 3/3 | 3/3 | -30,724.48 | -8,486.71 |
| 16 | Redis TCP client | 3/3 | 3/3 | 3/3 | -33,794.20 | -9,809.45 |

[Verified Pi scale measurements](pi-scale-summary.json) ·
[Paired differences versus current EMDA](pi-scale-paired.json) ·
[Exact cases, source patch and replay commands](raw-pi-scale.tar.gz).

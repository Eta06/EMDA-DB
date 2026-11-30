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

## Permuted keys and mixed widths on AtlasServer

A follow-up on the same x86-64 ext4 host and CPU assignment
used preallocated Store for both builds. Both executables used
the same key generator and independently synchronized boundary.
The write order used a deterministic affine permutation. One
fixture used 8-byte keys. The mixed-width fixture used 75%
8-byte and 25% 16-byte keys, which exercises the boxed-key
path in the candidate. All **52 cases verified 49,532,000 exact
key/value pairs** after reopen.

At 4,096,000 keys, packed short keys improved throughput
59.9%, reduced peak RSS 45.2% and reduced total CPU 39.4%.
With mixed widths, throughput improved 9.5%, peak RSS fell
37.5% and CPU fell 15.8%. The candidate led all three paired
batch medians, p99 values, completion windows and reopen
checks in both distributions. Single-key results varied.
The three-client short-key p99 rose from 1.177 to 1.298 ms.
At sixteen clients with mixed widths, p99 fell from 1.559
to 1.423 ms and improved in all five rounds.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Write window (ms) | Keys/s | CPU (s) | Peak RSS before reopen / total (MiB) | Reopen and verify (ms) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| permuted-short-mixed | 3 | control | 0.556 / 0.829 / 1.177 | 3.54 / 7.51 / 15.32 | 574.47 | 5,222 | 0.143 | 4.04 / 4.36 | 5.06 |
| permuted-short-mixed | 3 | candidate | 0.522 / 0.767 / 1.298 | 3.08 / 6.48 / 12.24 | 577.12 | 5,198 | 0.131 | 3.86 / 4.12 | 4.62 |
| permuted-short-mixed | 16 | control | 0.629 / 1.258 / 1.562 | 1.39 / 6.03 / 21.14 | 700.36 | 22,845 | 0.347 | 7.82 / 8.97 | 19.81 |
| permuted-short-mixed | 16 | candidate | 0.634 / 1.258 / 1.555 | 1.25 / 5.57 / 19.27 | 720.06 | 22,220 | 0.341 | 7.20 / 7.52 | 17.63 |
| permuted-short-batch-4m | 16 | control | 59.330 / 85.677 / 95.801 | — | 15,700.84 | 260,878 | 38.634 | 491.21 / 862.52 | 18,424.63 |
| permuted-short-batch-4m | 16 | candidate | 38.782 / 60.000 / 70.841 | — | 9,816.98 | 417,236 | 23.397 | 308.57 / 472.23 | 11,919.24 |
| permuted-mixed-mixed | 3 | control | 0.478 / 0.626 / 0.810 | 2.50 / 6.02 / 10.69 | 500.63 | 5,992 | 0.130 | 3.98 / 4.38 | 5.47 |
| permuted-mixed-mixed | 3 | candidate | 0.481 / 0.651 / 0.824 | 2.77 / 6.04 / 11.96 | 485.83 | 6,175 | 0.128 | 3.88 / 4.15 | 4.56 |
| permuted-mixed-mixed | 16 | control | 0.656 / 1.301 / 1.559 | 1.53 / 6.29 / 21.62 | 707.22 | 22,624 | 0.353 | 7.89 / 8.93 | 21.21 |
| permuted-mixed-mixed | 16 | candidate | 0.631 / 1.225 / 1.423 | 1.39 / 5.63 / 18.90 | 698.39 | 22,910 | 0.345 | 7.34 / 7.91 | 19.65 |
| permuted-mixed-batch-4m | 16 | control | 57.199 / 78.246 / 87.170 | — | 14,604.88 | 280,454 | 37.631 | 491.53 / 861.94 | 17,362.85 |
| permuted-mixed-batch-4m | 16 | candidate | 52.940 / 67.933 / 77.455 | — | 13,341.74 | 307,006 | 31.678 | 340.33 / 538.52 | 15,236.68 |

| Workload | Clients | Candidate p50 wins | Candidate p99 wins | Write completion wins | Reopen verification wins | Paired reopen change (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| permuted-short-mixed | 3 | 3/5 | 1/5 | 3/5 | 4/5 | -0.20 |
| permuted-short-mixed | 16 | 3/5 | 3/5 | 3/5 | 4/5 | -1.81 |
| permuted-short-batch-4m | 16 | 3/3 | 3/3 | 3/3 | 3/3 | -5,810.49 |
| permuted-mixed-mixed | 3 | 2/5 | 2/5 | 3/5 | 4/5 | -0.67 |
| permuted-mixed-mixed | 16 | 3/5 | 5/5 | 3/5 | 5/5 | -1.79 |
| permuted-mixed-batch-4m | 16 | 3/3 | 3/3 | 3/3 | 3/3 | -2,430.82 |

Write latency percentiles pool request samples across rotations.
CPU and peak RSS include setup and reopen verification.
[Verified mixed-width and permuted-key measurements](atlas-key-layout-summary.json) ·
[Exact cases, key generator, build log and verifier](raw-atlas-key-layout.tar.gz).

## Pinned single-key comparison on Pi 5

Seven rotated rounds at one, three and sixteen clients used
1,000 durable writes per client with immediate readback.
SQLite hit the 15-second busy timeout twice in the same
sixteen-client case. The runner preserved the original
86-case prefix and completed the matrix with unchanged
binaries, settings and rotation. All **105 cases verified
700,000 exact pairs** after reopen or Redis restart.

The candidate led every paired completion against SQLite,
LMDB and Redis and every one-client paired write median.
SQLite led four of seven three-client paired medians and
all seven sixteen-client medians. Candidate write p50
trailed SQLite by a paired median 7.08 µs at three clients
and 84.91 µs at sixteen.

Against current EMDA, the candidate reduced peak RSS in
every pair at all three client counts. At sixteen clients,
median peak RSS fell from 9.08 to 7.16 MiB. Pooled p99 fell
from 2.416 to 1.817 ms, while paired p99 improved in only
one of seven rounds and its median paired change was
+212.07 µs. The sixteen-client median completion window
increased from 0.564 to 0.577 s. The two concurrent
single-key p50 targets remain open.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.479 / 0.521 / 0.583 | 0.484 | 2,067 | 0.040 | 3.06 | — |
| 1 | SQLite | 1.121 / 1.308 / 1.677 | 1.018 | 982 | 0.041 | 4.38 | — |
| 1 | LMDB | 0.998 / 1.031 / 1.732 | 1.024 | 977 | 0.116 | 18.14 | — |
| 1 | Redis TCP client | 1.199 / 1.590 / 4.396 | 1.377 | 726 | 0.607 | 31.69 | 0.087 / 25.08 |
| 1 | EMDA candidate | 0.481 / 0.505 / 0.790 | 0.490 | 2,039 | 0.039 | 2.97 | — |
| 3 | SQLite | 0.492 / 1.218 / 1.489 | 2.294 | 1,308 | 0.132 | 5.06 | — |
| 3 | LMDB | 3.039 / 5.518 / 8.560 | 3.201 | 937 | 0.335 | 18.83 | — |
| 3 | Redis TCP client | 2.122 / 2.983 / 6.844 | 3.413 | 879 | 1.140 | 33.00 | 0.248 / 25.39 |
| 3 | EMDA candidate | 0.496 / 0.525 / 0.628 | 0.511 | 5,868 | 0.067 | 3.50 | — |
| 3 | EMDA control | 0.491 / 0.580 / 0.994 | 0.515 | 5,829 | 0.066 | 3.86 | — |
| 16 | LMDB | 16.508 / 40.792 / 111.674 | 17.015 | 940 | 1.487 | 25.30 | — |
| 16 | Redis TCP client | 2.682 / 12.888 / 23.933 | 5.742 | 2,787 | 5.044 | 41.81 | 0.741 / 27.23 |
| 16 | EMDA candidate | 0.560 / 0.784 / 1.817 | 0.577 | 27,729 | 0.191 | 7.16 | — |
| 16 | EMDA control | 0.558 / 2.050 / 2.416 | 0.564 | 28,363 | 0.197 | 9.08 | — |
| 16 | SQLite | 0.465 / 1.159 / 1.443 | 10.113 | 1,582 | 0.625 | 10.12 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | SQLite | 7/7 | 7/7 | 7/7 | -634.52 | -527.94 |
| 1 | LMDB | 7/7 | 7/7 | 7/7 | -521.29 | -537.83 |
| 1 | Redis TCP client | 7/7 | 7/7 | 7/7 | -723.82 | -890.92 |
| 3 | SQLite | 3/7 | 6/7 | 7/7 | +7.08 | -1,775.40 |
| 3 | LMDB | 7/7 | 7/7 | 7/7 | -2,533.42 | -2,713.09 |
| 3 | Redis TCP client | 7/7 | 7/7 | 7/7 | -1,632.26 | -2,897.04 |
| 16 | SQLite | 0/7 | 5/7 | 7/7 | +84.91 | -9,511.34 |
| 16 | LMDB | 7/7 | 7/7 | 7/7 | -15,881.05 | -16,399.80 |
| 16 | Redis TCP client | 7/7 | 7/7 | 7/7 | -2,046.38 | -5,126.69 |

Write percentiles pool samples across rounds. Paired wins
and deltas compare each original rotation's engine results.
Embedded and client CPU and peak RSS include setup through
verification. Redis server CPU covers the write interval.

[Verified single-key measurements](pi-mixed-summary.json) ·
[Paired differences versus current EMDA](pi-mixed-paired.json) ·
[Exact cases, prefix chain and retry logs](raw-pi-mixed.tar.gz).

## Engine adoption

The packed index is used by default for live Store and checkpoint
overlays on the development branch. It changes the in-memory keys
and value locations. The persisted encoding and sync gates are
unchanged. The Linux x86-64 default suite passed 1,925 tests with
one ignored. Rust 1.85 on macOS passed the library check and both
packed-key ordering tests. The production patch scopes the
relative key-size assertion to 64-bit targets.

[Default-suite and macOS logs](raw-adoption-tests.tar.gz).

With every feature enabled, the first check found two stale
index accesses in checkpoint verification and shard catch-up.
Commit `49c5dfbd` corrected those accesses. Warnings-denied
all-target Clippy and all 16 selected tests then passed. The
tests covered packed-key ordering, interrupted shard cutover,
checkpoint Store, checkpoint compaction and the SQLite oracle.
[Feature build, test logs and source fingerprints](raw-all-features.tar.gz).

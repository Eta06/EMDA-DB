# Compact value locations on the current KV engine

The candidate shrinks in-memory value locations from 24 to 16 bytes
and their optional form from 32 to 16 bytes. The candidate retains
the current key index, encoded log and checkpoint fields, and existing
synchronization. The source revision and the memory-only patch are
in the archive. The control uses the same engine and record layout.

AtlasServer x86-64 ext4 ran both embedded Store paths on CPUs 0–1.
Five rotations at one, three and sixteen clients covered single-key
writes with immediate reads. Three rotations per Store wrote 4,096,000
keys in atomic groups of 1,000. All **72 cases verified 49,552,000
exact pairs** after reopening. All-target warnings-denied Clippy
and 97 storage and recovery tests passed on the compact binary.

The cross-version drill used independent build targets. Each build
created stores that the other could open, checked empty values and
16 MiB values, then appended and deleted keys. The other build
verified those changes through log replay. Both also opened
standard stores using a checkpoint written by the other build
and verified the checkpoint tail. The archived first cross-version
attempt stopped before checking data because the shared Cargo target
returned identical binaries.

## AtlasServer

Peak RSS fell from 649 to 557 MiB for the default Store and from
636 to 572 MiB for preallocated Store. Batch throughput fell by
5.8% and 2.2% respectively. On preallocated Store the compact build
lost all three paired batch completion, p50 and p99 comparisons.
At sixteen clients in the preallocated mixed workload, its pooled
p50 fell from 675 to 658 µs and its median throughput grew 4.1%.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 0.946 / 1.287 / 2.070 | 4.76 / 12.06 / 21.13 | 1,026.20 | 974 | 0.083 | 3.54 |
| standard-mixed | 1 | compact | 0.921 / 1.220 / 1.589 | 4.78 / 12.00 / 19.76 | 992.92 | 1,007 | 0.080 | 3.55 |
| standard-mixed | 3 | control | 1.002 / 1.323 / 2.031 | 4.42 / 10.70 / 17.18 | 1,037.74 | 2,891 | 0.148 | 4.32 |
| standard-mixed | 3 | compact | 0.997 / 1.328 / 1.833 | 4.32 / 10.09 / 15.87 | 1,058.59 | 2,834 | 0.145 | 4.22 |
| standard-mixed | 16 | control | 1.103 / 2.209 / 2.689 | 1.84 / 6.95 / 14.43 | 1,268.49 | 12,613 | 0.388 | 9.17 |
| standard-mixed | 16 | compact | 1.063 / 2.080 / 2.517 | 1.74 / 6.48 / 13.23 | 1,281.35 | 12,487 | 0.390 | 8.70 |
| standard-batch-4m | 16 | control | 24.889 / 34.922 / 41.603 | — | 6,284.23 | 651,791 | 13.812 | 648.65 |
| standard-batch-4m | 16 | compact | 25.493 / 33.369 / 38.885 | — | 6,672.78 | 613,837 | 13.985 | 556.96 |
| preallocated-mixed | 1 | control | 0.465 / 0.610 / 0.823 | 3.87 / 11.34 / 17.29 | 484.60 | 2,064 | 0.083 | 3.59 |
| preallocated-mixed | 1 | compact | 0.477 / 0.639 / 0.809 | 3.94 / 11.88 / 17.77 | 497.52 | 2,010 | 0.085 | 3.63 |
| preallocated-mixed | 3 | control | 0.551 / 0.704 / 0.908 | 3.72 / 8.29 / 16.20 | 568.71 | 5,275 | 0.152 | 4.39 |
| preallocated-mixed | 3 | compact | 0.549 / 0.699 / 0.935 | 3.68 / 8.12 / 15.61 | 574.13 | 5,225 | 0.156 | 4.32 |
| preallocated-mixed | 16 | control | 0.675 / 1.364 / 1.694 | 1.59 / 6.83 / 22.43 | 754.83 | 21,197 | 0.379 | 9.45 |
| preallocated-mixed | 16 | compact | 0.658 / 1.337 / 1.601 | 1.48 / 6.40 / 22.16 | 725.22 | 22,062 | 0.357 | 9.08 |
| preallocated-batch-4m | 16 | control | 24.011 / 31.489 / 36.439 | — | 6,142.97 | 666,779 | 13.287 | 635.60 |
| preallocated-batch-4m | 16 | compact | 25.057 / 34.294 / 39.622 | — | 6,280.98 | 652,127 | 13.740 | 572.24 |

| Workload | Clients | Write p50 wins | Write p99 wins | Completion wins | Peak RSS wins | CPU wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | 3/5 | 4/5 | 4/5 | 1/5 | 3/5 |
| standard-mixed | 3 | 2/5 | 2/5 | 3/5 | 4/5 | 3/5 |
| standard-mixed | 16 | 4/5 | 3/5 | 3/5 | 5/5 | 3/5 |
| standard-batch-4m | 16 | 1/3 | 2/3 | 1/3 | 3/3 | 2/3 |
| preallocated-mixed | 1 | 1/5 | 1/5 | 1/5 | 1/5 | 1/5 |
| preallocated-mixed | 3 | 4/5 | 3/5 | 3/5 | 3/5 | 3/5 |
| preallocated-mixed | 16 | 4/5 | 3/5 | 4/5 | 5/5 | 5/5 |
| preallocated-batch-4m | 16 | 0/3 | 0/3 | 0/3 | 2/3 | 0/3 |

## Raspberry Pi 5

The NVMe ext4 match used CPUs 0–1 for embedded engines and clients
and CPUs 2–3 for the Redis TCP server. SQLite 3.54.1 used WAL/FULL
and a 15 s busy timeout, LMDB 1.0.2 synchronized data and metadata,
and Redis 8.12.0 used AOF with `appendfsync always`. All **15 batch
cases verified 61,440,000 exact pairs** at 4,096,000 keys per case.

Compact preallocated Store beat the current engine in all three
pairs for batch write p50, p99 and completion, and used less peak
RSS in two. Median throughput rose 1.4% from 676,910 to 686,540
keys/s. Peak RSS fell 9.6% from 623.72 to 563.86 MiB. The candidate
finished ahead of all three pinned competitors in every round.
SQLite led all three batch medians and two of the three per-round
p99 comparisons. The compact layout remains experimental.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | EMDA control | 24.476 / 29.054 / 32.597 | 6.051 | 676,910 | 11.074 | 623.72 | — |
| 16 | SQLite | 2.782 / 7.613 / 108.203 | 12.738 | 321,545 | 7.331 | 12.98 | — |
| 16 | LMDB | 50.651 / 98.826 / 144.511 | 13.370 | 306,356 | 8.736 | 565.02 | — |
| 16 | Redis TCP client | 54.554 / 97.789 / 118.480 | 14.973 | 273,556 | 28.324 | 51.62 | 10.247 / 522.88 |
| 16 | EMDA candidate | 23.642 / 27.675 / 30.551 | 5.966 | 686,540 | 10.947 | 563.86 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 16 | SQLite | 0/3 | 1/3 | 3/3 | +20,880.10 | -6,772.33 |
| 16 | LMDB | 3/3 | 3/3 | 3/3 | -26,991.71 | -7,403.92 |
| 16 | Redis TCP client | 3/3 | 3/3 | 3/3 | -30,858.18 | -9,010.67 |

CPU and peak RSS cover the process through exact reopen verification.
[Atlas summary](atlas-summary.json) · [Pi scale summary](pi-scale-summary.json) ·
[Raw results, build logs, and replay recipes](raw-results.tar.gz).

## Pi 5 single-key latency

Seven rotated rounds at one, three and sixteen clients used the same
pinned engines and transport settings. Each client wrote 1,000
single-key records with an immediate read after each write. All
**105 cases verified 700,000 exact pairs** after reopening. SQLite
hit its 15-second busy timeout during one sixteen-client round.
The runner retained the verified 82-case prefix and resumed the
remaining rotation with the same settings and binaries.

Against the current engine, the compact layout improved paired
write p50 in five of seven rounds at three clients, by 2.24 µs
at the median paired difference. At sixteen clients it improved
p50 in two rounds and raised pooled p99 from 4.14 to 4.33 ms.
The candidate finished ahead of SQLite, LMDB and Redis TCP in
every round at every client count. SQLite led write p50 in all
seven rounds at three and sixteen clients. The candidate leaves
both latency targets open and remains experimental.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.480 / 0.500 / 0.553 | 0.488 | 2,049 | 0.041 | 3.06 | — |
| 1 | SQLite | 1.084 / 1.195 / 1.431 | 0.980 | 1,021 | 0.041 | 4.38 | — |
| 1 | LMDB | 0.996 / 1.030 / 1.665 | 1.011 | 989 | 0.119 | 18.08 | — |
| 1 | Redis TCP client | 1.238 / 1.558 / 3.660 | 1.507 | 664 | 0.630 | 31.58 | 0.101 / 24.36 |
| 1 | EMDA candidate | 0.478 / 0.504 / 0.538 | 0.492 | 2,034 | 0.041 | 3.05 | — |
| 3 | SQLite | 0.468 / 1.164 / 1.293 | 2.205 | 1,361 | 0.107 | 5.06 | — |
| 3 | LMDB | 3.045 / 5.358 / 8.674 | 3.160 | 949 | 0.294 | 18.72 | — |
| 3 | Redis TCP client | 2.123 / 2.797 / 5.242 | 3.218 | 932 | 1.159 | 32.94 | 0.242 / 24.66 |
| 3 | EMDA candidate | 0.488 / 0.527 / 0.617 | 0.511 | 5,870 | 0.070 | 3.77 | — |
| 3 | EMDA control | 0.492 / 0.531 / 0.621 | 0.510 | 5,880 | 0.069 | 3.88 | — |
| 16 | LMDB | 16.446 / 34.591 / 48.640 | 16.870 | 948 | 1.359 | 24.81 | — |
| 16 | Redis TCP client | 2.670 / 4.924 / 7.874 | 5.771 | 2,773 | 5.158 | 41.80 | 0.788 / 26.50 |
| 16 | EMDA candidate | 0.565 / 0.697 / 4.327 | 0.600 | 26,672 | 0.212 | 8.53 | — |
| 16 | EMDA control | 0.564 / 1.007 / 4.144 | 0.590 | 27,112 | 0.215 | 9.05 | — |
| 16 | SQLite | 0.461 / 1.133 / 2.361 | 10.086 | 1,586 | 0.532 | 10.14 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | SQLite | 7/7 | 7/7 | 7/7 | -606.82 | -487.12 |
| 1 | LMDB | 7/7 | 7/7 | 7/7 | -521.35 | -530.51 |
| 1 | Redis TCP client | 7/7 | 7/7 | 7/7 | -769.41 | -1,001.18 |
| 3 | SQLite | 0/7 | 7/7 | 7/7 | +17.93 | -1,699.05 |
| 3 | LMDB | 7/7 | 7/7 | 7/7 | -2,556.09 | -2,645.20 |
| 3 | Redis TCP client | 7/7 | 7/7 | 7/7 | -1,631.62 | -2,692.27 |
| 16 | SQLite | 0/7 | 4/7 | 7/7 | +103.93 | -9,492.65 |
| 16 | LMDB | 7/7 | 7/7 | 7/7 | -15,860.10 | -16,262.71 |
| 16 | Redis TCP client | 7/7 | 6/7 | 7/7 | -2,101.73 | -5,166.33 |

[Pi single-key summary](pi-mixed-summary.json) ·
[Paired compact vs current differences](pi-mixed-paired.json) ·
[Single-key raw samples and retry logs](raw-pi-mixed.tar.gz).

### Write time in long requests

SQLite's low median coexisted with a longer workload window. At
sixteen clients, 137 of 112,000 SQLite writes took longer than
20 ms and accounted for 90.1% of its accumulated write time.
In the corresponding current EMDA runs, 454 writes above 20 ms
accounted for 16.5% of accumulated write time. The median ratio of
the longest to shortest client's accumulated write time was 6.72×
for SQLite and 1.01× for current EMDA.

The 20 ms cutoff describes the observed tail. The share pools
write call durations across clients and rounds, so overlapping
calls count separately. Client ratios compare sums of timed
writes within each round. The call durations combine storage,
scheduling and application time.
The matched p50 and wall-clock comparisons remain the latency and
completion measures. [Reproduce the table](tail-share.py) using
`pi/mixed.json` from the single-key archive and
[its verified summary](pi-mixed-summary.json).

| Clients | Build | Writes >20 ms | Share of write time in those writes | Median longest / shortest client write time | Maximum write |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | Current EMDA | 0 | 0.0% | 1.00× | 5.58 ms |
| 3 | Compact candidate | 0 | 0.0% | 1.00× | 5.96 ms |
| 3 | SQLite | 15 | 55.9% | 2.24× | 1,636.35 ms |
| 3 | LMDB | 10 | 0.5% | 1.03× | 73.69 ms |
| 3 | Redis TCP client | 0 | 0.0% | 1.09× | 12.24 ms |
| 16 | Current EMDA | 454 | 16.5% | 1.01× | 74.29 ms |
| 16 | Compact candidate | 384 | 14.8% | 1.01× | 63.48 ms |
| 16 | SQLite | 137 | 90.1% | 6.72× | 11,044.62 ms |
| 16 | LMDB | 31,477 | 56.5% | 1.04× | 163.58 ms |
| 16 | Redis TCP client | 2 | 0.0% | 1.03× | 22.44 ms |

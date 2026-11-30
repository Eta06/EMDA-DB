# Short inline keys on the current KV engine

This AtlasServer x86-64 ext4 experiment compares three builds on
CPUs 0–1. The control uses the current Vec-key index. Compact
packs value locations. Inline adds in-index storage for keys of
up to 15 bytes and uses boxed slices for longer keys. The builds
use the same key order on raw bytes, encoded data and independent
preallocated commit boundary. The archive includes source and
binary fingerprints.

The mixed fixture writes 1,000 single keys per client with
immediate reads. The large fixture writes 4,096,000 keys in atomic
batches of 1,000. Fixture keys are eight bytes. All **108 cases
verified 74,328,000 exact pairs** after reopening. Warnings-denied
all-target Clippy and 50 tests passed, including borrowed and
owned key ordering, ranges, transaction read sets and log recovery.

At 4,096,000 keys in preallocated Store, inline peak RSS was
344.68 MiB, down 46.6% from 645.72 MiB. Throughput rose 2.8%
from 641,406 to 659,411 keys/s and process CPU fell from 13.969 s
to 13.416 s. The inline build won all three paired batch p50 and
completion comparisons. Pooled p99 rose from 38.351 to 39.630 ms.
Default Store peak RSS fell from 678.90 to 353.77 MiB and median
throughput fell 1.1%.

The preallocated mixed three-client workload finished in
519.37 ms with inline versus 568.22 ms for control. At sixteen
clients it took 836.11 versus 815.79 ms, while pooled write p50
fell from 0.727 to 0.710 ms. Default Store three-client pooled
p99 rose from 2.730 to 3.808 ms. Inline storage remains experimental.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 0.941 / 1.254 / 1.780 | 5.08 / 12.85 / 21.49 | 1,001.42 | 999 | 0.085 | 3.50 |
| standard-mixed | 1 | compact | 0.952 / 1.256 / 1.830 | 4.91 / 12.76 / 20.88 | 1,025.46 | 975 | 0.090 | 3.53 |
| standard-mixed | 1 | inline | 0.936 / 1.230 / 1.737 | 4.62 / 11.67 / 19.46 | 957.28 | 1,045 | 0.083 | 3.59 |
| standard-mixed | 3 | control | 1.144 / 1.727 / 2.730 | 5.17 / 13.22 / 26.17 | 1,241.28 | 2,417 | 0.164 | 4.39 |
| standard-mixed | 3 | compact | 1.152 / 1.691 / 2.634 | 5.08 / 13.09 / 26.28 | 1,243.52 | 2,412 | 0.174 | 4.18 |
| standard-mixed | 3 | inline | 1.133 / 2.285 / 3.808 | 4.80 / 14.91 / 35.65 | 1,198.73 | 2,503 | 0.171 | 3.98 |
| standard-mixed | 16 | control | 1.119 / 2.298 / 3.361 | 1.84 / 7.10 / 14.51 | 1,286.30 | 12,439 | 0.390 | 9.23 |
| standard-mixed | 16 | compact | 1.063 / 2.130 / 2.763 | 1.83 / 6.76 / 13.89 | 1,174.87 | 13,619 | 0.377 | 8.74 |
| standard-mixed | 16 | inline | 1.045 / 2.043 / 2.533 | 1.50 / 5.80 / 11.93 | 1,186.36 | 13,487 | 0.351 | 7.66 |
| standard-batch-4m | 16 | control | 24.953 / 35.143 / 42.592 | — | 6,356.82 | 644,347 | 13.911 | 678.90 |
| standard-batch-4m | 16 | compact | 24.346 / 30.701 / 35.138 | — | 6,192.57 | 661,437 | 13.400 | 576.26 |
| standard-batch-4m | 16 | inline | 24.643 / 33.928 / 39.772 | — | 6,427.45 | 637,267 | 13.422 | 353.77 |
| preallocated-mixed | 1 | control | 0.439 / 0.571 / 0.852 | 3.46 / 7.83 / 11.53 | 443.06 | 2,257 | 0.074 | 3.65 |
| preallocated-mixed | 1 | compact | 0.445 / 0.600 / 0.957 | 3.55 / 7.96 / 12.00 | 467.84 | 2,137 | 0.075 | 3.69 |
| preallocated-mixed | 1 | inline | 0.451 / 0.575 / 0.670 | 3.51 / 7.91 / 11.73 | 472.55 | 2,116 | 0.077 | 3.50 |
| preallocated-mixed | 3 | control | 0.529 / 0.692 / 0.932 | 3.38 / 6.91 / 11.52 | 568.22 | 5,280 | 0.145 | 4.37 |
| preallocated-mixed | 3 | compact | 0.517 / 0.662 / 0.822 | 3.37 / 6.44 / 10.38 | 528.06 | 5,681 | 0.140 | 4.32 |
| preallocated-mixed | 3 | inline | 0.501 / 0.674 / 0.884 | 3.06 / 6.26 / 12.91 | 519.37 | 5,776 | 0.140 | 4.22 |
| preallocated-mixed | 16 | control | 0.727 / 1.529 / 1.982 | 1.77 / 7.48 / 23.93 | 815.79 | 19,613 | 0.410 | 9.54 |
| preallocated-mixed | 16 | compact | 0.661 / 1.326 / 1.622 | 1.55 / 6.56 / 21.61 | 714.82 | 22,383 | 0.363 | 9.06 |
| preallocated-mixed | 16 | inline | 0.710 / 1.516 / 2.085 | 1.48 / 6.67 / 22.22 | 836.11 | 19,136 | 0.388 | 8.08 |
| preallocated-batch-4m | 16 | control | 25.065 / 33.009 / 38.351 | — | 6,385.97 | 641,406 | 13.969 | 645.72 |
| preallocated-batch-4m | 16 | compact | 24.562 / 32.862 / 39.764 | — | 6,293.61 | 650,818 | 14.702 | 573.15 |
| preallocated-batch-4m | 16 | inline | 23.895 / 32.688 / 39.630 | — | 6,211.61 | 659,411 | 13.416 | 344.68 |

| Workload | Clients | Build | Control | Write p50 wins | Write p99 wins | Wall wins | Peak RSS wins |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | compact | control | 2/5 | 2/5 | 3/5 | 2/5 |
| standard-mixed | 1 | inline | control | 3/5 | 3/5 | 4/5 | 3/5 |
| standard-mixed | 1 | inline | compact | 3/5 | 3/5 | 3/5 | 2/5 |
| standard-mixed | 3 | compact | control | 3/5 | 2/5 | 3/5 | 4/5 |
| standard-mixed | 3 | inline | control | 3/5 | 2/5 | 3/5 | 5/5 |
| standard-mixed | 3 | inline | compact | 4/5 | 2/5 | 3/5 | 4/5 |
| standard-mixed | 16 | compact | control | 3/5 | 4/5 | 5/5 | 5/5 |
| standard-mixed | 16 | inline | control | 4/5 | 4/5 | 4/5 | 5/5 |
| standard-mixed | 16 | inline | compact | 2/5 | 1/5 | 2/5 | 5/5 |
| standard-batch-4m | 16 | compact | control | 3/3 | 3/3 | 3/3 | 3/3 |
| standard-batch-4m | 16 | inline | control | 2/3 | 2/3 | 2/3 | 3/3 |
| standard-batch-4m | 16 | inline | compact | 1/3 | 0/3 | 1/3 | 3/3 |
| preallocated-mixed | 1 | compact | control | 3/5 | 3/5 | 3/5 | 3/5 |
| preallocated-mixed | 1 | inline | control | 2/5 | 2/5 | 2/5 | 5/5 |
| preallocated-mixed | 1 | inline | compact | 3/5 | 4/5 | 4/5 | 4/5 |
| preallocated-mixed | 3 | compact | control | 2/5 | 3/5 | 3/5 | 3/5 |
| preallocated-mixed | 3 | inline | control | 4/5 | 2/5 | 4/5 | 5/5 |
| preallocated-mixed | 3 | inline | compact | 4/5 | 1/5 | 3/5 | 5/5 |
| preallocated-mixed | 16 | compact | control | 4/5 | 4/5 | 4/5 | 5/5 |
| preallocated-mixed | 16 | inline | control | 4/5 | 3/5 | 3/5 | 5/5 |
| preallocated-mixed | 16 | inline | compact | 2/5 | 2/5 | 2/5 | 5/5 |
| preallocated-batch-4m | 16 | compact | control | 2/3 | 1/3 | 2/3 | 3/3 |
| preallocated-batch-4m | 16 | inline | control | 3/3 | 1/3 | 3/3 | 3/3 |
| preallocated-batch-4m | 16 | inline | compact | 3/3 | 2/3 | 2/3 | 3/3 |

CPU and peak RSS cover setup through exact reopen verification.
[Verified summary](summary.json) ·
[Raw matrix, analyzer and source patch](raw-results.tar.gz).

## Raspberry Pi 5 scale

A second test ran preallocated Store on Pi 5 NVMe ext4. The
same current engine and the inline candidate were compared
with embedded SQLite 3.54.1 WAL/FULL and LMDB 1.0.2 with data
and metadata syncs. Redis 8.12.0 ran over loopback TCP with AOF
and `appendfsync always`. Embedded engines and clients used
CPUs 0–1. Redis server used CPUs 2–3. All **15 cases verified
61,440,000 exact pairs** at 4,096,000 keys per case.

Inline lowered the median peak RSS from 671.02 to 358.44 MiB,
a 46.6% reduction, and used less RSS in each paired round.
Throughput fell 5.1% from 680,795 to 645,883 keys/s. The
candidate was slower than the current engine in all three
paired completion and batch p50 comparisons. It completed every
paired workload ahead of the pinned competing engines. SQLite
led all three paired batch medians and one of three p99s.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | EMDA control | 23.758 / 27.942 / 31.410 | 6.016 | 680,795 | 11.017 | 671.02 | — |
| 16 | SQLite | 2.793 / 7.920 / 188.387 | 12.684 | 322,922 | 7.389 | 16.36 | — |
| 16 | LMDB | 50.844 / 99.569 / 147.530 | 13.443 | 304,687 | 8.686 | 584.70 | — |
| 16 | Redis TCP client | 55.104 / 98.191 / 120.739 | 14.982 | 273,389 | 28.428 | 51.70 | 10.289 / 521.12 |
| 16 | EMDA candidate | 24.732 / 29.291 / 33.376 | 6.342 | 645,883 | 11.740 | 358.44 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 16 | SQLite | 0/3 | 2/3 | 3/3 | +21,902.82 | -6,342.45 |
| 16 | LMDB | 3/3 | 3/3 | 3/3 | -26,364.82 | -7,101.59 |
| 16 | Redis TCP client | 3/3 | 3/3 | 3/3 | -30,509.26 | -8,669.51 |

[Pi scale summary](pi-scale-summary.json) ·
[Paired differences versus current EMDA](pi-scale-paired.json) ·
[Scale raw samples and runner](raw-pi-scale.tar.gz).

## Raspberry Pi 5 single-key latency

Each client issued 1,000 durable writes with immediate readback.
Seven rotated rounds at one, three and sixteen clients used the
same pinned engines and CPU assignments as the scale test. One
sixteen-client SQLite run reached its 15-second busy timeout.
The runner retained 86 verified cases and resumed with the
same settings and binaries. All **105 cases verified 700,000
exact pairs** after reopening.

The inline candidate led completion against every pinned
competitor in every round. SQLite led six of seven paired write
medians at three clients and all seven at sixteen. Against
current EMDA, inline reduced the median paired p50 by 3.83 µs
at three clients and 7.61 µs at sixteen. It increased the
sixteen-client paired p99 by 171.04 µs and raised the paired
completion window by 8.08 ms. It stays experimental given the
tail and scale regressions.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.475 / 0.498 / 0.542 | 0.480 | 2,085 | 0.042 | 3.06 | — |
| 1 | SQLite | 1.094 / 1.213 / 1.619 | 1.001 | 999 | 0.042 | 4.38 | — |
| 1 | LMDB | 1.002 / 1.037 / 1.695 | 1.024 | 976 | 0.129 | 18.12 | — |
| 1 | Redis TCP client | 1.221 / 1.472 / 3.255 | 1.440 | 694 | 0.645 | 31.66 | 0.094 / 24.25 |
| 1 | EMDA candidate | 0.478 / 0.508 / 0.552 | 0.489 | 2,047 | 0.045 | 2.97 | — |
| 3 | SQLite | 0.466 / 1.181 / 1.332 | 2.197 | 1,365 | 0.100 | 5.06 | — |
| 3 | LMDB | 3.044 / 5.305 / 8.592 | 3.133 | 957 | 0.289 | 18.83 | — |
| 3 | Redis TCP client | 2.128 / 2.804 / 5.295 | 3.245 | 924 | 1.142 | 33.00 | 0.247 / 24.56 |
| 3 | EMDA candidate | 0.489 / 0.532 / 0.791 | 0.506 | 5,929 | 0.070 | 3.52 | — |
| 3 | EMDA control | 0.491 / 0.524 / 0.870 | 0.508 | 5,904 | 0.071 | 3.86 | — |
| 16 | LMDB | 16.413 / 63.728 / 124.687 | 16.952 | 944 | 1.411 | 25.31 | — |
| 16 | Redis TCP client | 2.729 / 6.962 / 10.055 | 5.826 | 2,746 | 5.180 | 41.69 | 0.792 / 26.39 |
| 16 | EMDA candidate | 0.564 / 0.672 / 1.257 | 0.587 | 27,267 | 0.203 | 7.16 | — |
| 16 | EMDA control | 0.564 / 0.674 / 1.193 | 0.589 | 27,143 | 0.209 | 9.09 | — |
| 16 | SQLite | 0.461 / 1.191 / 2.599 | 10.264 | 1,559 | 0.591 | 10.14 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | SQLite | 7/7 | 7/7 | 7/7 | -618.29 | -513.92 |
| 1 | LMDB | 7/7 | 7/7 | 7/7 | -527.48 | -538.95 |
| 1 | Redis TCP client | 7/7 | 7/7 | 7/7 | -732.61 | -946.60 |
| 3 | SQLite | 1/7 | 7/7 | 7/7 | +25.38 | -1,688.15 |
| 3 | LMDB | 7/7 | 7/7 | 7/7 | -2,550.62 | -2,627.23 |
| 3 | Redis TCP client | 7/7 | 7/7 | 7/7 | -1,641.90 | -2,740.04 |
| 16 | SQLite | 0/7 | 6/7 | 7/7 | +106.46 | -9,626.58 |
| 16 | LMDB | 7/7 | 7/7 | 7/7 | -15,803.52 | -16,390.16 |
| 16 | Redis TCP client | 7/7 | 7/7 | 7/7 | -2,096.14 | -5,239.58 |

[Pi single-key summary](pi-mixed-summary.json) ·
[Paired differences versus current EMDA](pi-mixed-paired.json) ·
[Exact samples, prefix and retry logs](raw-pi-mixed.tar.gz).

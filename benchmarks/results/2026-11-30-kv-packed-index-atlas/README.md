# Packed 16-byte KV keys on Atlas

The packed index stores keys of up to eight bytes ending in a
nonzero byte directly in a 16-byte entry. Other keys use boxed
storage. The [key-shape diagnostic](../2026-11-30-kv-short-key-layout/README.md)
describes the encoding and verifies decoded bytes and ordering.
The prior inline build stores keys of up to 15 bytes in a 24-byte
entry. Both candidates use the compact value location. The
preallocated path waits for the independent log and boundary syncs.

AtlasServer ran on x86-64 ext4 virtio with CPUs 0–1. Each mixed
client wrote and read back 1,000 keys. Each large batch case
wrote 4,096,000 keys in atomic groups of 1,000. The 108 timed
cases verified 74,328,000 exact pairs after reopen. Peak RSS and
process CPU cover setup through verification. The packed build
passed warnings-denied Clippy and 48 index, checkpoint, log,
atomic-batch and read-set tests.

At 4,096,000 keys, packed peak RSS fell from 627.73 to 328.75 MiB
on the default Store and from 668.86 to 321.52 MiB on the
preallocated Store relative to the original control. On the
same fixtures the packed build finished more slowly than
control and inline on both paths. Relative to the prior inline
build, preallocated batch p99 rose from 46.572 to 50.636 ms and
the packed build lost completion in all three paired rounds.
It also increased the preallocated sixteen-client mixed p50
from 0.707 to 0.740 ms relative to inline. The memory savings
come with a measured throughput and latency cost.

In an untimed compatibility fixture, the control and packed
executables alternated opening and writing the same stores.
The two paths verified 73,728 exact reopened pairs through
ordered pagination and point reads. The key set included
5-, 8-, 15-, 16- and 32-byte keys, with both zero-ending and
nonzero-ending eight-byte keys. Every cross-open succeeded.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 1.168 / 1.715 / 2.533 | 6.78 / 22.41 / 39.61 | 1,234.36 | 810 | 0.119 | 3.50 |
| standard-mixed | 1 | inline | 1.057 / 1.611 / 2.510 | 5.99 / 18.57 / 34.93 | 1,106.05 | 904 | 0.111 | 3.48 |
| standard-mixed | 1 | packed | 1.028 / 1.588 / 2.500 | 6.06 / 18.21 / 36.10 | 1,117.33 | 895 | 0.106 | 3.57 |
| standard-mixed | 3 | control | 1.215 / 1.979 / 2.990 | 5.42 / 15.75 / 31.41 | 1,261.88 | 2,377 | 0.191 | 4.33 |
| standard-mixed | 3 | inline | 1.224 / 1.837 / 2.916 | 5.09 / 13.62 / 25.76 | 1,331.27 | 2,253 | 0.197 | 3.95 |
| standard-mixed | 3 | packed | 1.216 / 1.796 / 2.736 | 5.37 / 14.62 / 27.55 | 1,294.87 | 2,317 | 0.185 | 3.98 |
| standard-mixed | 16 | control | 1.423 / 3.241 / 5.147 | 2.42 / 9.82 / 25.16 | 1,657.42 | 9,654 | 0.504 | 9.19 |
| standard-mixed | 16 | inline | 1.349 / 2.846 / 3.856 | 1.88 / 7.71 / 18.39 | 1,671.10 | 9,575 | 0.477 | 7.84 |
| standard-mixed | 16 | packed | 1.441 / 3.228 / 4.827 | 2.05 / 9.06 / 23.55 | 1,696.35 | 9,432 | 0.499 | 7.40 |
| standard-batch-4m | 16 | control | 31.264 / 47.171 / 53.001 | — | 8,111.84 | 504,941 | 16.415 | 627.73 |
| standard-batch-4m | 16 | inline | 30.236 / 40.033 / 46.065 | — | 7,777.41 | 526,654 | 16.232 | 345.20 |
| standard-batch-4m | 16 | packed | 32.781 / 49.035 / 57.141 | — | 8,601.74 | 476,183 | 17.636 | 328.75 |
| preallocated-mixed | 1 | control | 0.629 / 0.952 / 1.817 | 5.26 / 18.00 / 27.43 | 708.48 | 1,411 | 0.116 | 3.65 |
| preallocated-mixed | 1 | inline | 0.609 / 0.911 / 1.684 | 5.11 / 16.36 / 22.77 | 656.59 | 1,523 | 0.112 | 3.66 |
| preallocated-mixed | 1 | packed | 0.603 / 0.912 / 1.585 | 5.09 / 14.65 / 20.84 | 676.35 | 1,479 | 0.107 | 3.50 |
| preallocated-mixed | 3 | control | 0.700 / 1.190 / 2.201 | 4.69 / 13.54 / 22.67 | 753.42 | 3,982 | 0.196 | 4.54 |
| preallocated-mixed | 3 | inline | 0.639 / 0.924 / 1.886 | 4.30 / 10.35 / 17.91 | 679.46 | 4,415 | 0.167 | 4.09 |
| preallocated-mixed | 3 | packed | 0.677 / 1.305 / 2.349 | 4.58 / 13.37 / 24.39 | 730.06 | 4,109 | 0.191 | 4.03 |
| preallocated-mixed | 16 | control | 0.727 / 1.500 / 1.941 | 1.72 / 7.28 / 24.79 | 846.93 | 18,892 | 0.405 | 9.55 |
| preallocated-mixed | 16 | inline | 0.707 / 1.474 / 2.022 | 1.51 / 6.43 / 21.59 | 846.86 | 18,893 | 0.391 | 8.05 |
| preallocated-mixed | 16 | packed | 0.740 / 1.538 / 2.184 | 1.56 / 6.89 / 23.14 | 870.80 | 18,374 | 0.415 | 7.64 |
| preallocated-batch-4m | 16 | control | 29.304 / 41.016 / 47.206 | — | 7,744.25 | 528,908 | 15.808 | 668.86 |
| preallocated-batch-4m | 16 | inline | 28.390 / 39.222 / 46.572 | — | 7,450.92 | 549,731 | 15.276 | 374.57 |
| preallocated-batch-4m | 16 | packed | 29.787 / 43.537 / 50.636 | — | 7,912.68 | 517,650 | 16.318 | 321.52 |

| Workload | Clients | Build | Control | Write p50 wins | Write p99 wins | Wall wins | Peak RSS wins |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | inline | control | 5/5 | 3/5 | 5/5 | 4/5 |
| standard-mixed | 1 | packed | control | 5/5 | 3/5 | 5/5 | 2/5 |
| standard-mixed | 1 | packed | inline | 3/5 | 3/5 | 3/5 | 3/5 |
| standard-mixed | 3 | inline | control | 2/5 | 2/5 | 2/5 | 5/5 |
| standard-mixed | 3 | packed | control | 2/5 | 2/5 | 3/5 | 5/5 |
| standard-mixed | 3 | packed | inline | 2/5 | 3/5 | 2/5 | 2/5 |
| standard-mixed | 16 | inline | control | 3/5 | 1/5 | 3/5 | 5/5 |
| standard-mixed | 16 | packed | control | 2/5 | 2/5 | 2/5 | 5/5 |
| standard-mixed | 16 | packed | inline | 1/5 | 2/5 | 2/5 | 5/5 |
| standard-batch-4m | 16 | inline | control | 2/3 | 3/3 | 2/3 | 3/3 |
| standard-batch-4m | 16 | packed | control | 1/3 | 2/3 | 1/3 | 3/3 |
| standard-batch-4m | 16 | packed | inline | 1/3 | 1/3 | 1/3 | 3/3 |
| preallocated-mixed | 1 | inline | control | 4/5 | 2/5 | 4/5 | 3/5 |
| preallocated-mixed | 1 | packed | control | 4/5 | 4/5 | 4/5 | 4/5 |
| preallocated-mixed | 1 | packed | inline | 2/5 | 3/5 | 2/5 | 4/5 |
| preallocated-mixed | 3 | inline | control | 4/5 | 4/5 | 4/5 | 5/5 |
| preallocated-mixed | 3 | packed | control | 3/5 | 2/5 | 2/5 | 5/5 |
| preallocated-mixed | 3 | packed | inline | 1/5 | 2/5 | 1/5 | 2/5 |
| preallocated-mixed | 16 | inline | control | 4/5 | 3/5 | 3/5 | 5/5 |
| preallocated-mixed | 16 | packed | control | 2/5 | 1/5 | 2/5 | 5/5 |
| preallocated-mixed | 16 | packed | inline | 1/5 | 1/5 | 2/5 | 5/5 |
| preallocated-batch-4m | 16 | inline | control | 2/3 | 2/3 | 2/3 | 3/3 |
| preallocated-batch-4m | 16 | packed | control | 1/3 | 1/3 | 1/3 | 3/3 |
| preallocated-batch-4m | 16 | packed | inline | 1/3 | 0/3 | 0/3 | 3/3 |

The [summary](summary.json) includes all paired measurements and
binary fingerprints. The [raw archive](raw-results.tar.gz)
includes exact timings, source recipes and the compatibility log.

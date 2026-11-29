# Inline short keys in the Atlas KV index

The inline build stores keys of up to 15 bytes directly in the
ordered index and boxes longer keys. It uses the same compact
value locations as the boxed build. All three builds preserve
bytewise ordering, the on-disk format, and the sync and publication
rules of their selected Store. The preallocated path still waits
for two independent file syncs before acknowledgement.

The mixed fixture issued 1,000 durable single-key writes and
immediate reads per client. Each of the large batch cases wrote
4,096,000 keys in atomic groups of 1,000. All **108 cases verified
74,328,000 exact key/value pairs** after reopening. These embedded
runs pinned the benchmark to CPUs 0–1 on AtlasServer x86-64 ext4
with virtio storage. CPU and peak RSS cover setup through reopen.
Warnings-denied Clippy and 47 index, checkpoint, atomic-batch,
preallocated-log and read-set tests passed on the inline build.

At 4,096,000 keys, the inline index reduced peak RSS on both paths.
Preallocated Store went from 617.01 to 350.32 MiB and grew from
568,734 to 634,724 keys/s. The inline build led its control in all
three paired rounds on batch p50, p99, completion and memory.
On the default Store, peak RSS fell from 677.43 to 361.72 MiB and
throughput rose from 562,490 to 616,722 keys/s. Default Store batch
p99 rose from 43.893 to 45.108 ms.

The preallocated sixteen-client mixed write p50 fell from 0.811
to 0.740 ms and the inline build led that control on p50, p99 and
completion in all five paired rounds. Its pooled p99 was higher
than the boxed build's. Default Store three-client mixed p99 rose
from 1.895 to 2.904 ms. The inline default Store build lost that
metric and completion in all five paired rounds. These results
support an ARM64 trial and leave the index experimental.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 0.906 / 1.330 / 2.147 | 4.66 / 13.62 / 25.71 | 984.90 | 1,015 | 0.084 | 3.52 |
| standard-mixed | 1 | boxed | 0.895 / 1.198 / 2.084 | 4.56 / 11.97 / 19.59 | 979.02 | 1,021 | 0.079 | 3.48 |
| standard-mixed | 1 | inline | 0.879 / 1.216 / 2.216 | 4.18 / 10.74 / 17.00 | 919.54 | 1,088 | 0.075 | 3.52 |
| standard-mixed | 3 | control | 0.927 / 1.233 / 1.895 | 3.90 / 9.19 / 15.24 | 989.56 | 3,032 | 0.133 | 4.28 |
| standard-mixed | 3 | boxed | 0.989 / 1.735 / 2.772 | 4.25 / 11.28 / 21.04 | 999.88 | 3,000 | 0.134 | 4.24 |
| standard-mixed | 3 | inline | 1.023 / 1.785 / 2.904 | 4.25 / 11.56 / 22.83 | 1,087.42 | 2,759 | 0.144 | 3.95 |
| standard-mixed | 16 | control | 1.100 / 2.193 / 2.877 | 1.68 / 6.38 / 12.87 | 1,255.93 | 12,740 | 0.366 | 9.28 |
| standard-mixed | 16 | boxed | 1.055 / 2.058 / 2.515 | 1.62 / 6.01 / 12.29 | 1,234.00 | 12,966 | 0.365 | 8.28 |
| standard-mixed | 16 | inline | 1.062 / 2.145 / 2.857 | 1.42 / 5.58 / 11.91 | 1,234.08 | 12,965 | 0.359 | 7.79 |
| standard-batch-4m | 16 | control | 27.960 / 39.057 / 43.893 | — | 7,281.91 | 562,490 | 14.911 | 677.43 |
| standard-batch-4m | 16 | boxed | 25.912 / 35.545 / 42.173 | — | 6,755.98 | 606,278 | 13.700 | 528.81 |
| standard-batch-4m | 16 | inline | 25.609 / 36.914 / 45.108 | — | 6,641.57 | 616,722 | 13.586 | 361.72 |
| preallocated-mixed | 1 | control | 0.497 / 0.679 / 0.944 | 3.89 / 11.87 / 18.50 | 518.29 | 1,929 | 0.089 | 3.70 |
| preallocated-mixed | 1 | boxed | 0.486 / 0.666 / 1.052 | 3.94 / 12.40 / 18.57 | 536.49 | 1,864 | 0.090 | 3.70 |
| preallocated-mixed | 1 | inline | 0.510 / 0.677 / 0.892 | 4.30 / 14.00 / 20.51 | 533.64 | 1,874 | 0.092 | 3.54 |
| preallocated-mixed | 3 | control | 0.562 / 0.753 / 1.038 | 3.60 / 7.49 / 14.07 | 600.87 | 4,993 | 0.157 | 4.41 |
| preallocated-mixed | 3 | boxed | 0.572 / 0.769 / 1.136 | 3.61 / 8.22 / 16.82 | 593.84 | 5,052 | 0.157 | 4.26 |
| preallocated-mixed | 3 | inline | 0.564 / 0.766 / 1.116 | 3.66 / 7.55 / 15.73 | 593.25 | 5,057 | 0.151 | 4.07 |
| preallocated-mixed | 16 | control | 0.811 / 1.851 / 2.840 | 1.98 / 8.65 / 29.18 | 928.65 | 17,229 | 0.457 | 9.54 |
| preallocated-mixed | 16 | boxed | 0.763 / 1.637 / 2.160 | 1.81 / 7.78 / 26.22 | 826.86 | 19,350 | 0.415 | 8.70 |
| preallocated-mixed | 16 | inline | 0.740 / 1.662 / 2.453 | 1.56 / 7.08 / 24.51 | 799.10 | 20,023 | 0.377 | 8.00 |
| preallocated-batch-4m | 16 | control | 28.228 / 39.084 / 44.153 | — | 7,201.96 | 568,734 | 14.534 | 617.01 |
| preallocated-batch-4m | 16 | boxed | 26.669 / 36.511 / 42.937 | — | 6,978.98 | 586,905 | 14.630 | 481.70 |
| preallocated-batch-4m | 16 | inline | 25.038 / 33.666 / 39.202 | — | 6,453.20 | 634,724 | 13.501 | 350.32 |

| Workload | Clients | Build | Control | Write p50 wins | Write p99 wins | Wall wins | Peak RSS wins |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | boxed | control | 3/5 | 2/5 | 2/5 | 2/5 |
| standard-mixed | 1 | inline | control | 4/5 | 2/5 | 4/5 | 3/5 |
| standard-mixed | 1 | inline | boxed | 3/5 | 1/5 | 2/5 | 3/5 |
| standard-mixed | 3 | boxed | control | 1/5 | 1/5 | 1/5 | 3/5 |
| standard-mixed | 3 | inline | control | 1/5 | 0/5 | 0/5 | 5/5 |
| standard-mixed | 3 | inline | boxed | 3/5 | 2/5 | 2/5 | 5/5 |
| standard-mixed | 16 | boxed | control | 4/5 | 3/5 | 4/5 | 5/5 |
| standard-mixed | 16 | inline | control | 3/5 | 2/5 | 2/5 | 5/5 |
| standard-mixed | 16 | inline | boxed | 1/5 | 1/5 | 1/5 | 5/5 |
| standard-batch-4m | 16 | boxed | control | 2/3 | 2/3 | 2/3 | 3/3 |
| standard-batch-4m | 16 | inline | control | 3/3 | 2/3 | 3/3 | 3/3 |
| standard-batch-4m | 16 | inline | boxed | 2/3 | 2/3 | 2/3 | 3/3 |
| preallocated-mixed | 1 | boxed | control | 3/5 | 3/5 | 2/5 | 4/5 |
| preallocated-mixed | 1 | inline | control | 1/5 | 2/5 | 2/5 | 5/5 |
| preallocated-mixed | 1 | inline | boxed | 1/5 | 4/5 | 2/5 | 5/5 |
| preallocated-mixed | 3 | boxed | control | 1/5 | 0/5 | 1/5 | 3/5 |
| preallocated-mixed | 3 | inline | control | 3/5 | 2/5 | 3/5 | 5/5 |
| preallocated-mixed | 3 | inline | boxed | 3/5 | 2/5 | 3/5 | 5/5 |
| preallocated-mixed | 16 | boxed | control | 4/5 | 4/5 | 4/5 | 5/5 |
| preallocated-mixed | 16 | inline | control | 5/5 | 5/5 | 5/5 | 5/5 |
| preallocated-mixed | 16 | inline | boxed | 3/5 | 4/5 | 4/5 | 5/5 |
| preallocated-batch-4m | 16 | boxed | control | 2/3 | 2/3 | 2/3 | 3/3 |
| preallocated-batch-4m | 16 | inline | control | 3/3 | 3/3 | 3/3 | 3/3 |
| preallocated-batch-4m | 16 | inline | boxed | 2/3 | 3/3 | 2/3 | 3/3 |

The [summary](summary.json) contains all cells and binary digests.
The [raw archive](raw-results.tar.gz) holds the individual request
times, source generator, build logs, queue and driver. Apply the
inline source generator to the boxed source from the
[earlier x86 index comparison](../2026-11-30-kv-x86-index-scale/README.md)
and format the result to reproduce the candidate build.

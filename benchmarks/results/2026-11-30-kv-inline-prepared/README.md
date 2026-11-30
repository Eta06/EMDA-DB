# Prepare inline KV keys without intermediate vectors

This AydinServer x86-64 ext4 experiment compares the Vec-key
control, the [packed index](../2026-11-30-kv-inline-key-word/README.md)
and a candidate that also stores short keys inline in the
admission queue, pending-write map and prepared update list.
All three builds precede the contiguous batch recovery change.
The candidate patch layers on top of the packed build. Byte
ordering, record encoding and commit sync rules remain the same.

CPUs 0–1 ran 1,000 single-key writes with immediate reads
per client at one, three and sixteen clients and three
4,096,000-key batch rounds on each Store path. All **108 cases
verified 74,328,000 exact pairs**. Warnings-denied all-target
Clippy and 81 tests passed.

At 4,096,000 keys, direct key preparation increased default
Store throughput from 531,466 to 568,059 keys/s against packed.
Preallocated Store throughput fell from 568,010 to 554,848
keys/s while pooled batch p99 rose from 61.120 to 76.338 ms.
Full-process CPU fell on both paths. The mixed workload and
batch results support retaining the distinct packed candidate
for the next comparison.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 5.031 / 7.217 / 36.092 | 10.40 / 20.19 / 30.18 | 5,711.10 | 175 | 0.094 | 3.39 |
| standard-mixed | 1 | packed | 5.097 / 10.007 / 36.309 | 11.30 / 22.79 / 32.63 | 5,895.99 | 170 | 0.143 | 3.34 |
| standard-mixed | 1 | prepared | 5.084 / 7.416 / 36.157 | 11.02 / 21.80 / 31.82 | 5,861.68 | 171 | 0.136 | 3.31 |
| standard-mixed | 3 | control | 5.269 / 7.709 / 36.223 | 4.83 / 18.48 / 27.26 | 6,056.14 | 495 | 0.183 | 4.13 |
| standard-mixed | 3 | packed | 5.153 / 9.240 / 36.255 | 4.49 / 17.96 / 25.82 | 5,856.04 | 512 | 0.187 | 3.89 |
| standard-mixed | 3 | prepared | 5.254 / 10.816 / 36.327 | 4.55 / 19.65 / 28.25 | 6,112.11 | 491 | 0.285 | 3.89 |
| standard-mixed | 16 | control | 5.329 / 11.760 / 36.704 | 2.25 / 12.61 / 24.00 | 7,588.31 | 2,109 | 0.550 | 8.89 |
| standard-mixed | 16 | packed | 5.322 / 11.595 / 36.596 | 2.09 / 12.42 / 23.25 | 7,604.38 | 2,104 | 0.529 | 7.49 |
| standard-mixed | 16 | prepared | 5.319 / 11.458 / 36.637 | 2.03 / 11.30 / 21.03 | 7,408.54 | 2,160 | 0.441 | 7.43 |
| standard-batch-4m | 16 | control | 34.210 / 65.779 / 83.993 | — | 8,983.50 | 455,947 | 7.474 | 601.56 |
| standard-batch-4m | 16 | packed | 26.945 / 37.630 / 62.603 | — | 7,706.99 | 531,466 | 6.245 | 359.75 |
| standard-batch-4m | 16 | prepared | 29.586 / 35.929 / 60.929 | — | 7,210.52 | 568,059 | 5.681 | 402.04 |
| preallocated-mixed | 1 | control | 2.574 / 4.628 / 6.833 | 7.19 / 16.65 / 26.90 | 2,950.12 | 339 | 0.137 | 3.42 |
| preallocated-mixed | 1 | packed | 2.517 / 4.487 / 7.237 | 8.27 / 19.22 / 29.29 | 2,939.48 | 340 | 0.151 | 3.34 |
| preallocated-mixed | 1 | prepared | 2.526 / 3.998 / 7.484 | 7.61 / 16.30 / 24.67 | 2,912.37 | 343 | 0.146 | 3.39 |
| preallocated-mixed | 3 | control | 2.556 / 6.021 / 17.626 | 3.81 / 12.24 / 19.36 | 3,064.35 | 979 | 0.203 | 4.17 |
| preallocated-mixed | 3 | packed | 2.539 / 4.640 / 8.315 | 3.65 / 11.49 / 18.96 | 2,937.01 | 1,021 | 0.193 | 4.01 |
| preallocated-mixed | 3 | prepared | 2.577 / 4.304 / 7.705 | 3.74 / 11.80 / 18.08 | 2,887.77 | 1,039 | 0.201 | 4.03 |
| preallocated-mixed | 16 | control | 2.735 / 5.666 / 12.792 | 2.11 / 8.42 / 16.81 | 3,529.23 | 4,534 | 0.473 | 9.25 |
| preallocated-mixed | 16 | packed | 2.704 / 5.448 / 15.133 | 1.96 / 7.80 / 15.81 | 3,420.90 | 4,677 | 0.409 | 7.77 |
| preallocated-mixed | 16 | prepared | 2.711 / 5.381 / 11.293 | 2.01 / 7.90 / 16.58 | 3,295.16 | 4,856 | 0.417 | 7.75 |
| preallocated-batch-4m | 16 | control | 30.834 / 40.907 / 62.900 | — | 8,237.96 | 497,210 | 8.078 | 651.22 |
| preallocated-batch-4m | 16 | packed | 27.585 / 35.500 / 61.120 | — | 7,211.14 | 568,010 | 6.636 | 364.75 |
| preallocated-batch-4m | 16 | prepared | 27.901 / 62.388 / 76.338 | — | 7,382.21 | 554,848 | 6.104 | 380.32 |

| Workload | Clients | Build | Control | Write p50 wins | Write p99 wins | Wall wins | Peak RSS wins |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | packed | control | 2/5 | 1/5 | 1/5 | 5/5 |
| standard-mixed | 1 | prepared | control | 1/5 | 1/5 | 1/5 | 5/5 |
| standard-mixed | 1 | prepared | packed | 3/5 | 3/5 | 4/5 | 4/5 |
| standard-mixed | 3 | packed | control | 4/5 | 2/5 | 4/5 | 5/5 |
| standard-mixed | 3 | prepared | control | 2/5 | 4/5 | 2/5 | 5/5 |
| standard-mixed | 3 | prepared | packed | 1/5 | 2/5 | 1/5 | 2/5 |
| standard-mixed | 16 | packed | control | 4/5 | 3/5 | 4/5 | 5/5 |
| standard-mixed | 16 | prepared | control | 3/5 | 2/5 | 4/5 | 5/5 |
| standard-mixed | 16 | prepared | packed | 2/5 | 3/5 | 4/5 | 3/5 |
| standard-batch-4m | 16 | packed | control | 3/3 | 3/3 | 3/3 | 3/3 |
| standard-batch-4m | 16 | prepared | control | 3/3 | 3/3 | 3/3 | 3/3 |
| standard-batch-4m | 16 | prepared | packed | 2/3 | 2/3 | 2/3 | 0/3 |
| preallocated-mixed | 1 | packed | control | 4/5 | 2/5 | 2/5 | 4/5 |
| preallocated-mixed | 1 | prepared | control | 4/5 | 2/5 | 4/5 | 4/5 |
| preallocated-mixed | 1 | prepared | packed | 3/5 | 2/5 | 3/5 | 3/5 |
| preallocated-mixed | 3 | packed | control | 2/5 | 2/5 | 2/5 | 4/5 |
| preallocated-mixed | 3 | prepared | control | 2/5 | 5/5 | 4/5 | 5/5 |
| preallocated-mixed | 3 | prepared | packed | 1/5 | 4/5 | 4/5 | 2/5 |
| preallocated-mixed | 16 | packed | control | 2/5 | 2/5 | 3/5 | 5/5 |
| preallocated-mixed | 16 | prepared | control | 4/5 | 4/5 | 3/5 | 5/5 |
| preallocated-mixed | 16 | prepared | packed | 3/5 | 4/5 | 4/5 | 2/5 |
| preallocated-batch-4m | 16 | packed | control | 3/3 | 2/3 | 3/3 | 3/3 |
| preallocated-batch-4m | 16 | prepared | control | 3/3 | 1/3 | 2/3 | 3/3 |
| preallocated-batch-4m | 16 | prepared | packed | 2/3 | 1/3 | 2/3 | 0/3 |

[Verified Aydin results](summary.json) ·
[Exact cases, source patches and verification](raw-results.tar.gz).

# Compare packed short index keys as words

The candidate adds a numeric comparison of the inline key's
zero-padded bytes followed by its length. Equal padded bytes
order the shorter key first. Keys longer than 15 bytes keep
the slice comparator. Tests compare borrowed ordering and
equality across lengths 0–17, zero suffixes and heap keys.
The key and value encodings on disk are outside this diagnostic.

The standalone Rust harness measures insertion into a BTreeMap
using the two inline-key comparators. Each run inserts 524,288
distinct entries and checks every sorted key and value after
timing. It compares ordered eight-byte keys, permuted eight-byte
keys, and permuted keys with 25% of entries using a sixteen-byte
key. Each host verified 22,020,096 exact pairs in 42 runs.
The Aydin run pinned two CPUs. The macOS scheduler selected
the CPUs for the local ARM64 run.

The comparator won all seven paired rounds with eight-byte keys
on both hosts. Mixed key lengths improved in seven of seven
on macOS and four of seven on Aydin. The timings cover index
insertion without storage or commit coordination.

| Host | Keys | Slice median (ms) | Word median (ms) | Paired wins |
| --- | --- | ---: | ---: | ---: |
| macOS ARM64 | ordered | 47.92 | 24.95 | 7/7 |
| macOS ARM64 | random | 51.64 | 41.05 | 7/7 |
| macOS ARM64 | mixed | 59.67 | 51.59 | 7/7 |
| Aydin x86-64 | ordered | 147.59 | 69.14 | 7/7 |
| Aydin x86-64 | random | 163.13 | 109.48 | 7/7 |
| Aydin x86-64 | mixed | 228.71 | 158.86 | 4/7 |

[Source, toolchains, paired timings and test log](raw-results.tar.gz).

## AtlasServer engine comparison

Three matched builds used the same engine sources before the
contiguous-batch recovery change. Control is the Vec-key
implementation. Inline is the [short-key candidate](../2026-11-30-kv-current-inline-index/README.md)
with compact value locations and the slice comparator. Packed
adds the word comparator. Both Store paths ran on x86-64 ext4
on CPUs 0–1. All **108 cases verified 74,328,000 exact pairs**.
Packed passed all-target warnings-denied Clippy and 51 storage,
recovery, key ordering and transaction tests.

At 4,096,000 keys, packed preallocated Store reached 879,260 keys/s
and 355.49 MiB peak RSS. Control reached 682,233 keys/s and
674.98 MiB. Inline with the slice comparator reached 674,943 keys/s
and 350.36 MiB. Packed won all paired batch p50, p99 and
completion comparisons on both Store paths against both references.
At sixteen clients in the preallocated mixed workload, packed
reduced pooled write p50 from 0.639 to 0.626 ms against inline and
raised pooled p99 from 1.518 to 1.546 ms. The current source and
ARM64 NVMe comparison remain separate verification steps.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 0.855 / 1.164 / 1.630 | 4.21 / 10.60 / 16.61 | 904.04 | 1,106 | 0.075 | 3.56 |
| standard-mixed | 1 | inline | 0.844 / 1.135 / 1.830 | 4.16 / 11.45 / 18.98 | 900.99 | 1,110 | 0.075 | 3.46 |
| standard-mixed | 1 | packed | 0.862 / 1.198 / 1.894 | 4.16 / 11.38 / 18.29 | 929.32 | 1,076 | 0.075 | 3.50 |
| standard-mixed | 3 | control | 0.919 / 1.347 / 2.053 | 3.74 / 9.64 / 16.17 | 1,003.26 | 2,990 | 0.139 | 4.27 |
| standard-mixed | 3 | inline | 0.884 / 1.138 / 1.746 | 3.59 / 8.69 / 12.79 | 936.32 | 3,204 | 0.131 | 3.93 |
| standard-mixed | 3 | packed | 0.902 / 1.220 / 1.886 | 3.60 / 8.98 / 13.99 | 977.11 | 3,070 | 0.135 | 4.05 |
| standard-mixed | 16 | control | 1.068 / 2.082 / 2.594 | 1.67 / 6.44 / 13.14 | 1,201.53 | 13,316 | 0.368 | 9.23 |
| standard-mixed | 16 | inline | 1.078 / 2.376 / 3.576 | 1.54 / 6.40 / 16.00 | 1,167.42 | 13,705 | 0.355 | 7.50 |
| standard-mixed | 16 | packed | 1.075 / 2.174 / 2.814 | 1.45 / 5.82 / 12.66 | 1,237.86 | 12,926 | 0.364 | 7.45 |
| standard-batch-4m | 16 | control | 23.381 / 30.757 / 35.512 | — | 5,969.18 | 686,191 | 12.960 | 691.21 |
| standard-batch-4m | 16 | inline | 23.330 / 30.671 / 35.535 | — | 6,050.88 | 676,927 | 12.930 | 351.03 |
| standard-batch-4m | 16 | packed | 18.918 / 25.194 / 29.744 | — | 4,933.10 | 830,310 | 10.686 | 357.29 |
| preallocated-mixed | 1 | control | 0.464 / 0.627 / 0.846 | 3.62 / 11.26 / 18.00 | 492.74 | 2,029 | 0.084 | 3.70 |
| preallocated-mixed | 1 | inline | 0.450 / 0.603 / 0.837 | 3.36 / 12.23 / 16.88 | 485.38 | 2,060 | 0.081 | 3.58 |
| preallocated-mixed | 1 | packed | 0.463 / 0.592 / 0.730 | 3.77 / 13.26 / 18.68 | 471.87 | 2,119 | 0.078 | 3.64 |
| preallocated-mixed | 3 | control | 0.554 / 0.800 / 1.141 | 3.72 / 7.55 / 15.95 | 568.13 | 5,280 | 0.149 | 4.41 |
| preallocated-mixed | 3 | inline | 0.509 / 0.714 / 1.018 | 3.18 / 6.40 / 12.01 | 524.24 | 5,723 | 0.128 | 4.03 |
| preallocated-mixed | 3 | packed | 0.510 / 0.702 / 1.114 | 3.19 / 6.33 / 12.64 | 532.51 | 5,634 | 0.132 | 4.16 |
| preallocated-mixed | 16 | control | 0.633 / 1.254 / 1.542 | 1.45 / 6.27 / 21.36 | 691.99 | 23,122 | 0.343 | 9.50 |
| preallocated-mixed | 16 | inline | 0.639 / 1.266 / 1.518 | 1.31 / 5.76 / 20.30 | 712.61 | 22,453 | 0.353 | 8.07 |
| preallocated-mixed | 16 | packed | 0.626 / 1.251 / 1.546 | 1.23 / 5.44 / 18.59 | 710.08 | 22,533 | 0.335 | 8.02 |
| preallocated-batch-4m | 16 | control | 23.664 / 31.653 / 36.446 | — | 6,003.81 | 682,233 | 13.178 | 674.98 |
| preallocated-batch-4m | 16 | inline | 23.485 / 30.295 / 34.971 | — | 6,068.66 | 674,943 | 13.082 | 350.36 |
| preallocated-batch-4m | 16 | packed | 18.082 / 24.637 / 28.192 | — | 4,658.46 | 879,260 | 10.611 | 355.49 |

| Workload | Clients | Build | Control | Write p50 wins | Write p99 wins | Wall wins | Peak RSS wins |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | inline | control | 3/5 | 2/5 | 4/5 | 4/5 |
| standard-mixed | 1 | packed | control | 2/5 | 3/5 | 2/5 | 4/5 |
| standard-mixed | 1 | packed | inline | 2/5 | 2/5 | 1/5 | 1/5 |
| standard-mixed | 3 | inline | control | 4/5 | 4/5 | 4/5 | 5/5 |
| standard-mixed | 3 | packed | control | 4/5 | 3/5 | 4/5 | 5/5 |
| standard-mixed | 3 | packed | inline | 2/5 | 2/5 | 2/5 | 1/5 |
| standard-mixed | 16 | inline | control | 3/5 | 3/5 | 2/5 | 5/5 |
| standard-mixed | 16 | packed | control | 2/5 | 2/5 | 2/5 | 5/5 |
| standard-mixed | 16 | packed | inline | 3/5 | 1/5 | 3/5 | 3/5 |
| standard-batch-4m | 16 | inline | control | 1/3 | 1/3 | 2/3 | 3/3 |
| standard-batch-4m | 16 | packed | control | 3/3 | 3/3 | 3/3 | 3/3 |
| standard-batch-4m | 16 | packed | inline | 3/3 | 3/3 | 3/3 | 1/3 |
| preallocated-mixed | 1 | inline | control | 3/5 | 2/5 | 3/5 | 4/5 |
| preallocated-mixed | 1 | packed | control | 2/5 | 2/5 | 3/5 | 5/5 |
| preallocated-mixed | 1 | packed | inline | 0/5 | 4/5 | 2/5 | 1/5 |
| preallocated-mixed | 3 | inline | control | 4/5 | 2/5 | 4/5 | 5/5 |
| preallocated-mixed | 3 | packed | control | 4/5 | 2/5 | 3/5 | 5/5 |
| preallocated-mixed | 3 | packed | inline | 2/5 | 2/5 | 2/5 | 2/5 |
| preallocated-mixed | 16 | inline | control | 3/5 | 3/5 | 3/5 | 5/5 |
| preallocated-mixed | 16 | packed | control | 3/5 | 2/5 | 3/5 | 5/5 |
| preallocated-mixed | 16 | packed | inline | 3/5 | 3/5 | 3/5 | 5/5 |
| preallocated-batch-4m | 16 | inline | control | 2/3 | 2/3 | 2/3 | 3/3 |
| preallocated-batch-4m | 16 | packed | control | 3/3 | 3/3 | 3/3 | 3/3 |
| preallocated-batch-4m | 16 | packed | inline | 3/3 | 3/3 | 3/3 | 1/3 |

CPU and peak RAM cover setup through exact reopen verification.
[Verified Atlas results](atlas-summary.json) ·
[Raw Atlas samples, source patch and verifier](raw-atlas.tar.gz).

# Compact value locations at scale on Pi 5 NVMe

The candidate packs each in-memory value location from 24 bytes to
16 and its optional representation from 32 to 16. The same Store
format persists both files and uses the existing recovery and
publication rules. The [macOS diagnostic](../2026-11-30-kv-compact-location-smoke/README.md)
verified that the two builds reopen each other's data.

Two separately built Linux ARM64 binaries ran on Raspberry Pi 5 NVMe
ext4 on CPUs 0–1. The mixed workload writes and immediately reads
1,000 keys per client. The batch workloads issue atomic groups of
1,000 keys. Each 1M case writes 1,024,000 keys and each 4M case
writes 4,096,000 keys. All **72 cases verified 31,446,000 exact
key/value pairs** after reopening. Process CPU and RSS include setup
and verification. The ARM64 candidate passed warnings-denied
all-target Clippy and 695 storage and transaction tests.

At 4,096,000 keys, peak process RSS fell from **617.88 to 550.53 MiB**
(10.9%) and throughput rose from **645,216 to 664,009 keys/s** (2.9%).
At 1,024,000 keys peak RSS fell from 154.61 to 131.44 MiB (15.0%).
The 16-client mixed median declined about 1% and pooled p99 fell
from 1.644 to 0.818 ms. Three-client mixed p99 rose from 0.668 to
0.877 ms. The 16,000-key batch window lengthened from 21.72 to
22.41 ms. The change remains an experimental build.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | baseline | 0.491 / 0.531 / 0.668 | 501.68 | 5,980 | 0.065 | 3.84 |
| mixed | 3 | compact | 0.492 / 0.626 / 0.877 | 514.21 | 5,834 | 0.066 | 3.64 |
| mixed | 16 | baseline | 0.566 / 0.798 / 1.644 | 582.46 | 27,470 | 0.201 | 9.09 |
| mixed | 16 | compact | 0.560 / 0.616 / 0.818 | 578.08 | 27,678 | 0.199 | 8.58 |
| batch | 16 | baseline | 19.127 / 26.976 / 28.094 | 21.72 | 736,815 | 0.044 | 9.11 |
| batch | 16 | compact | 19.366 / 35.071 / 37.039 | 22.41 | 713,988 | 0.043 | 8.62 |
| batch-1m | 16 | baseline | 23.382 / 29.274 / 35.635 | 1,490.68 | 686,933 | 2.666 | 154.61 |
| batch-1m | 16 | compact | 23.249 / 30.555 / 37.689 | 1,469.56 | 696,806 | 2.665 | 131.44 |
| batch-4m | 16 | baseline | 24.339 / 32.773 / 40.446 | 6,348.26 | 645,216 | 11.351 | 617.88 |
| batch-4m | 16 | compact | 24.433 / 31.533 / 39.434 | 6,168.59 | 664,009 | 11.029 | 550.53 |

| Workload | Clients | Candidate p50 wins | Candidate p99 wins | Candidate completion wins |
| --- | ---: | ---: | ---: | ---: |
| mixed | 3 | 3/9 | 4/9 | 3/9 |
| mixed | 16 | 7/9 | 5/9 | 5/9 |
| batch | 16 | 6/12 | 7/12 | 5/12 |
| batch-1m | 16 | 2/3 | 2/3 | 2/3 |
| batch-4m | 16 | 2/3 | 2/3 | 2/3 |

Higher counts in the paired tables mean the candidate was faster
in more of the same rounds. The [summary](summary.json) includes
read percentiles, per-round win counts and binary fingerprints.
The [raw archive](raw-results.tar.gz) holds the release build and
test log, source patch, runner and exact timings. The
[x86 scale report](../2026-11-30-kv-x86-index-scale/README.md)
compares both compact locations and boxed keys on a separate host.

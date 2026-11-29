# Boxed KV index keys at scale on Pi 5 NVMe

The candidate also boxes the immutable index keys in the existing
ordered tree. Both release builds use the compact value location from
the [preceding trial](../2026-11-30-kv-pi-compact-scale/README.md).
They retain the same synchronization, recovery and publication rules.

Two separately built Linux ARM64 binaries ran on Raspberry Pi 5 NVMe
ext4 on CPUs 0–1. Mixed clients write and immediately read 1,000
keys. Batch clients commit 1,000 keys per request, with up to
4,096,000 keys per case. All **72 cases verified 31,446,000 exact
key/value pairs** on reopen. The ARM64 candidate passed
warnings-denied all-target Clippy and 695 storage and transaction
tests. Process CPU and RSS include setup and reopen.

At 4,096,000 keys, boxing reduced peak RSS from 599.95 to
495.84 MiB (17.4%) compared with the compact build measured in
this rotation. Median throughput increased from 654,790 to
662,513 keys/s. At sixteen mixed clients, the boxed build
raised write p99 from 1.070 to 2.932 ms and lost that metric
in all nine paired rounds. Boxing remains experimental.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | compact | 0.486 / 0.603 / 0.684 | 496.57 | 6,041 | 0.067 | 3.78 |
| mixed | 3 | boxed | 0.486 / 0.565 / 0.823 | 503.79 | 5,955 | 0.066 | 3.72 |
| mixed | 16 | compact | 0.557 / 0.622 / 1.070 | 573.20 | 27,914 | 0.200 | 8.56 |
| mixed | 16 | boxed | 0.571 / 0.876 / 2.932 | 600.40 | 26,649 | 0.231 | 8.22 |
| batch | 16 | compact | 18.075 / 21.379 / 21.725 | 20.82 | 768,387 | 0.041 | 8.88 |
| batch | 16 | boxed | 17.719 / 19.763 / 20.631 | 19.91 | 803,761 | 0.041 | 8.62 |
| batch-1m | 16 | compact | 23.301 / 27.745 / 34.206 | 1,463.48 | 699,703 | 2.645 | 140.47 |
| batch-1m | 16 | boxed | 23.618 / 29.238 / 34.029 | 1,470.77 | 696,235 | 2.649 | 111.23 |
| batch-4m | 16 | compact | 24.125 / 31.408 / 38.614 | 6,255.44 | 654,790 | 11.118 | 599.95 |
| batch-4m | 16 | boxed | 24.026 / 31.398 / 39.301 | 6,182.52 | 662,513 | 11.095 | 495.84 |

| Workload | Clients | Candidate p50 wins | Candidate p99 wins | Candidate completion wins |
| --- | ---: | ---: | ---: | ---: |
| mixed | 3 | 4/9 | 3/9 | 5/9 |
| mixed | 16 | 3/9 | 0/9 | 1/9 |
| batch | 16 | 8/12 | 8/12 | 8/12 |
| batch-1m | 16 | 1/3 | 2/3 | 1/3 |
| batch-4m | 16 | 2/3 | 1/3 | 2/3 |

The [summary](summary.json) includes read latency, paired win counts,
binary fingerprints, and verification totals. The
[raw archive](raw-results.tar.gz) contains all samples, the exact
source patch and the commands and logs for the build and tests.

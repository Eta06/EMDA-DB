# Compact live-key indexes at four million keys on Linux x86

Three isolated release builds ran on the same x86-64 Linux 6.12.118
host with ext4 on a virtio disk. All fixtures ran through the embedded
preallocated Store on CPUs 0–1. The control uses the in-memory
index from `297307e6`. The compact build reduces the value location
from 24 to 16 bytes; the boxed build adds 16-byte immutable key
headers in place of 24-byte vector headers. Both keep the same
record encoding, key ordering, independent data and boundary syncs,
and verification after reopening.

There were three rotated rounds per workload. Mixed requests
write and immediately read 1,000 distinct keys per client.
The two scale workloads use 16 clients and atomic groups of 1,000
keys, reaching 1,024,000 and 4,096,000 keys per case. All 36 cases
verified 46,251,000 exact pairs after reopening. CPU and peak RSS
cover the full process, including setup and reopen.

| Workload | Clients | Index | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | control | 0.503 / 0.681 / 0.931 | 2.9 / 6.9 / 14.0 | 503.42 | 5,959 | 0.133 | 4.41 |
| mixed | 3 | compact | 0.518 / 0.723 / 1.059 | 3.0 / 7.4 / 15.4 | 544.07 | 5,514 | 0.146 | 4.45 |
| mixed | 3 | boxed | 0.498 / 0.627 / 0.771 | 2.9 / 6.5 / 12.5 | 511.03 | 5,870 | 0.131 | 4.26 |
| mixed | 16 | control | 0.696 / 1.429 / 1.760 | 1.7 / 7.0 / 23.8 | 785.03 | 20,381 | 0.396 | 9.55 |
| mixed | 16 | compact | 0.728 / 1.566 / 2.050 | 1.9 / 7.5 / 24.1 | 782.13 | 20,457 | 0.396 | 9.07 |
| mixed | 16 | boxed | 0.724 / 1.568 / 2.101 | 1.7 / 7.4 / 26.9 | 787.29 | 20,323 | 0.385 | 8.79 |
| batch-1m | 16 | control | 22.657 / 29.264 / 34.491 | — | 1514.97 | 675,919 | 3.115 | 162.12 |
| batch-1m | 16 | compact | 20.602 / 26.338 / 30.159 | — | 1317.67 | 777,127 | 2.866 | 148.24 |
| batch-1m | 16 | boxed | 21.095 / 28.481 / 32.279 | — | 1332.71 | 768,360 | 3.015 | 126.47 |
| batch-4m | 16 | control | 25.063 / 34.289 / 39.093 | — | 6475.21 | 632,567 | 13.103 | 636.02 |
| batch-4m | 16 | compact | 24.184 / 33.453 / 40.026 | — | 6384.93 | 641,510 | 13.387 | 565.53 |
| batch-4m | 16 | boxed | 23.981 / 33.349 / 42.037 | — | 6149.07 | 666,117 | 13.233 | 508.96 |


At 4,096,000 keys, the boxed index reduced peak RSS from 636.02
to 508.96 MiB and raised throughput from 632,567 to 666,117 keys/s.
Write p99 rose from 39.093 to 42.037 ms. At 1,024,000 keys,
the boxed build used the least memory and the compact build had
the highest throughput and lowest write p99. At 16 clients in
the short mixed workload, both candidates raised write p99.
Candidate selection still requires the Pi 5 NVMe comparison.

The paired rounds show where the result repeated. At 4,096,000
keys the boxed index used less memory and finished faster in all
three rounds, and its p99 was higher in all three. At 1,024,000
keys it improved all three measures in every round. Both
candidates had a lower 16-client mixed p99 in one of three
rounds. The summary records paired results by workload.

Each candidate passed 29 focused atomic batch, checkpoint view,
preallocated log, and read-set transaction tests. Previous
[macOS runs and Linux block replay](../2026-11-30-kv-boxed-index-smoke/README.md)
cover the cross-open checks and software crash cuts. A physical
power cut for the preallocated layout remains open.

The first benchmark launch used an invalid command-line flag order
and stopped before a timed case. The completed matrix used the
same three compiled binaries with the corrected invocation.
[Summary](summary.json) and the [raw archive](raw-results.tar.gz)
include exact counts, samples, source patches and build fingerprints.

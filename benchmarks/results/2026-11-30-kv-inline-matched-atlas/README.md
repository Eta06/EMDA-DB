# Atlas matched durable KV with the inline index

This AtlasServer x86-64 ext4 virtio fixture compared the short-key
index with the prior preallocated control and three pinned engines.
All 75 cases verified 500,000 exact reopened key/value pairs.
Each client wrote 1,000 distinct keys and immediately checked
the value after each durable write.

EMDA used the preallocated Store and waited for both independent
file syncs. SQLite 3.54.1 used WAL/FULL and a 15-second lock wait.
LMDB 1.0.2 synchronized data and metadata and ran embedded with EMDA
and SQLite on CPUs 0–1. Redis 8.12.0 used loopback TCP and AOF
with `appendfsync=always`, with its server on CPUs 2–3. Process
CPU and peak RSS include setup through reopen verification.
Redis server CPU covers the timed window.

The inline candidate led both single-client targets in all five
paired rounds. SQLite led write p50 in all paired rounds at
three and sixteen clients. The candidate finished the sixteen-client
workload in 0.796 s versus 5.249 s for Redis over TCP, the nearest
competitor on completion.

The sixteen-client inline write p50 rose from 0.685 to 0.701 ms
relative to the EMDA control in this rotation. The same binary
improved that metric in the earlier EMDA-only rotation. Peak RSS
fell from 9.61 to 8.17 MiB in this comparison. The memory result
repeated across both rotations, and the latency lead did not.
[EMDA-only short and large-scale comparison](../2026-11-30-kv-inline-index-atlas/README.md)

| Clients | Target | EMDA candidate (ms) | Closest competitor (ms) | Paired wins |
| ---: | --- | ---: | --- | ---: |
| 1 | p50 | 0.495 | LMDB 0.693 | 5/5 |
| 1 | completion | 522.861 | LMDB 733.043 | 5/5 |
| 3 | p50 | 0.549 | SQLite 0.357 | 0/5 |
| 16 | p50 | 0.701 | SQLite 0.368 | 0/5 |

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.488 / 0.655 / 1.011 | 0.497 | 2,014 | 0.085 | 3.72 | — |
| 1 | EMDA candidate | 0.495 / 0.706 / 1.005 | 0.523 | 1,913 | 0.085 | 3.61 | — |
| 1 | SQLite | 0.942 / 1.265 / 1.637 | 0.897 | 1,115 | 0.100 | 4.92 | — |
| 1 | LMDB | 0.693 / 1.004 / 1.647 | 0.733 | 1,364 | 0.172 | 19.72 | — |
| 1 | Redis TCP client | 1.137 / 1.558 / 2.146 | 1.440 | 694 | 0.878 | 34.08 | 0.164 / 30.09 |
| 3 | EMDA control | 0.525 / 0.694 / 0.909 | 0.532 | 5,643 | 0.135 | 4.41 | — |
| 3 | EMDA candidate | 0.549 / 0.767 / 0.994 | 0.598 | 5,013 | 0.156 | 4.05 | — |
| 3 | SQLite | 0.357 / 1.092 / 1.387 | 1.740 | 1,724 | 0.216 | 5.63 | — |
| 3 | LMDB | 0.794 / 4.607 / 21.122 | 2.229 | 1,346 | 0.426 | 20.54 | — |
| 3 | Redis TCP client | 1.827 / 3.010 / 4.342 | 3.154 | 951 | 1.648 | 35.34 | 0.423 / 30.02 |
| 16 | EMDA control | 0.685 / 1.380 / 1.734 | 0.769 | 20,808 | 0.367 | 9.61 | — |
| 16 | EMDA candidate | 0.701 / 1.415 / 1.708 | 0.796 | 20,099 | 0.384 | 8.17 | — |
| 16 | SQLite | 0.368 / 1.014 / 1.430 | 8.264 | 1,936 | 1.169 | 10.81 | — |
| 16 | LMDB | 0.876 / 50.798 / 133.492 | 12.631 | 1,267 | 2.156 | 26.77 | — |
| 16 | Redis TCP client | 2.411 / 4.130 / 5.530 | 5.249 | 3,048 | 6.714 | 44.21 | 0.938 / 31.20 |

Each row below summarizes per-client write medians. For each round,
the fastest and slowest medians are taken across clients. The table
then reports the median across rounds for each endpoint and its ratio.

| Clients | Engine | Fastest client p50 (ms) | Slowest client p50 (ms) | Spread |
| ---: | --- | ---: | ---: | ---: |
| 3 | EMDA candidate | 0.575 | 0.575 | 1.00× |
| 3 | EMDA control | 0.511 | 0.513 | 1.00× |
| 3 | LMDB | 0.777 | 0.874 | 1.07× |
| 3 | Redis TCP client | 1.799 | 1.934 | 1.03× |
| 3 | SQLite | 0.325 | 0.886 | 2.66× |
| 16 | EMDA candidate | 0.700 | 0.708 | 1.01× |
| 16 | EMDA control | 0.676 | 0.684 | 1.01× |
| 16 | LMDB | 0.789 | 0.967 | 1.20× |
| 16 | Redis TCP client | 2.423 | 2.496 | 1.04× |
| 16 | SQLite | 0.337 | 0.830 | 2.65× |

[Summary](summary.json) includes read latency and paired round
counts. The [raw archive](raw-results.tar.gz) retains the original
samples and exact invocation.

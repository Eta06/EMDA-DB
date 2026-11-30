# One-inode durable KV against pinned engines on Atlas

This AtlasServer x86-64 ext4 virtio fixture compared two preallocated layouts in the same EMDA executable
against three pinned engines.
All 75 cases verified 500,000 exact reopened key/value pairs.
Each client wrote 1,000 distinct keys and immediately checked
the value after each durable write.

Control EMDA used independent, parallel log and boundary
syncs. Inline places the boundary and records in the same
file and uses one successful sync to cover both ranges.
The Pi recovery and layout experiments are documented
[here](../2026-11-30-kv-one-inode/README.md). SQLite 3.54.1 used WAL/FULL and a 15-second lock wait.
LMDB 1.0.2 synchronized data and metadata and ran embedded with EMDA
and SQLite on CPUs 0–1. Redis 8.12.0 used loopback TCP and AOF
with `appendfsync=always`, with its server on CPUs 2–3. Process
CPU and peak RSS include setup through reopen verification.
Redis server CPU covers the timed window.

| Clients | Target | EMDA candidate (ms) | Closest competitor (ms) | Paired wins |
| ---: | --- | ---: | --- | ---: |
| 1 | p50 | 0.377 | LMDB 0.743 | 5/5 |
| 1 | completion | 393.874 | LMDB 779.666 | 5/5 |
| 3 | p50 | 0.510 | SQLite 0.556 | 3/5 |
| 16 | p50 | 0.713 | SQLite 0.493 | 0/5 |

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.501 / 0.728 / 1.217 | 0.512 | 1,952 | 0.088 | 3.55 | — |
| 1 | EMDA inline | 0.377 / 0.516 / 0.700 | 0.394 | 2,539 | 0.073 | 3.53 | — |
| 1 | SQLite | 1.000 / 1.955 / 3.039 | 0.930 | 1,075 | 0.112 | 4.96 | — |
| 1 | LMDB | 0.743 / 1.250 / 1.942 | 0.780 | 1,283 | 0.200 | 19.71 | — |
| 1 | Redis TCP client | 1.271 / 1.739 / 2.586 | 1.650 | 606 | 0.947 | 34.11 | 0.203 / 30.06 |
| 3 | EMDA control | 0.696 / 1.179 / 1.957 | 0.741 | 4,046 | 0.189 | 4.18 | — |
| 3 | EMDA inline | 0.510 / 0.877 / 1.509 | 0.533 | 5,626 | 0.150 | 4.11 | — |
| 3 | SQLite | 0.556 / 1.799 / 3.201 | 2.416 | 1,242 | 0.321 | 5.63 | — |
| 3 | LMDB | 0.943 / 7.803 / 30.353 | 2.646 | 1,134 | 0.525 | 20.62 | — |
| 3 | Redis TCP client | 2.001 / 3.247 / 4.359 | 3.398 | 883 | 1.842 | 35.34 | 0.479 / 30.23 |
| 16 | EMDA control | 0.961 / 2.288 / 3.443 | 1.116 | 14,342 | 0.529 | 8.04 | — |
| 16 | EMDA inline | 0.713 / 1.522 / 2.277 | 0.843 | 18,986 | 0.453 | 8.07 | — |
| 16 | SQLite | 0.493 / 1.507 / 2.547 | 10.888 | 1,469 | 1.650 | 10.86 | — |
| 16 | LMDB | 1.167 / 77.280 / 174.624 | 17.584 | 910 | 3.190 | 26.71 | — |
| 16 | Redis TCP client | 3.265 / 6.245 / 8.497 | 7.126 | 2,245 | 8.507 | 44.25 | 1.429 / 30.98 |

| Clients | Inline against | Write p50 wins | Write p99 wins | Completion wins |
| ---: | --- | ---: | ---: | ---: |
| 1 | EMDA control | 5/5 | 5/5 | 5/5 |
| 1 | SQLite | 5/5 | 5/5 | 5/5 |
| 1 | LMDB | 5/5 | 5/5 | 5/5 |
| 1 | Redis TCP client | 5/5 | 5/5 | 5/5 |
| 3 | EMDA control | 5/5 | 4/5 | 5/5 |
| 3 | SQLite | 3/5 | 5/5 | 5/5 |
| 3 | LMDB | 5/5 | 5/5 | 5/5 |
| 3 | Redis TCP client | 5/5 | 5/5 | 5/5 |
| 16 | EMDA control | 5/5 | 4/5 | 5/5 |
| 16 | SQLite | 0/5 | 4/5 | 5/5 |
| 16 | LMDB | 5/5 | 5/5 | 5/5 |
| 16 | Redis TCP client | 5/5 | 5/5 | 5/5 |

Each row below summarizes per-client write medians. For each round, the fastest and slowest medians are taken across clients. The table then reports the median across rounds for each endpoint and its ratio.

| Clients | Engine | Fastest client p50 (ms) | Slowest client p50 (ms) | Spread |
| ---: | --- | ---: | ---: | ---: |
| 3 | EMDA inline | 0.505 | 0.508 | 1.01× |
| 3 | EMDA control | 0.678 | 0.684 | 1.01× |
| 3 | LMDB | 0.876 | 0.908 | 1.08× |
| 3 | Redis TCP client | 2.000 | 2.025 | 1.02× |
| 3 | SQLite | 0.474 | 1.053 | 2.34× |
| 16 | EMDA inline | 0.710 | 0.725 | 1.02× |
| 16 | EMDA control | 0.903 | 0.921 | 1.02× |
| 16 | LMDB | 1.079 | 1.281 | 1.19× |
| 16 | Redis TCP client | 3.177 | 3.300 | 1.04× |
| 16 | SQLite | 0.452 | 1.104 | 2.44× |

[Summary](summary.json) includes read latency and paired round counts. The [raw archive](raw-results.tar.gz) retains the original samples and exact invocation.

The one-inode path improved write p50 in every round against the
same-binary control and the LMDB and Redis configurations. It also
finished every round ahead of all three competitors at all tested
client counts. Compared with SQLite at sixteen clients, inline EMDA
completed the workload in 0.843 seconds versus 10.888 seconds.
SQLite led write p50 in all five paired rounds. The inline engine
also had a slightly higher pooled write p95 than SQLite at this
concurrency. The three-client pooled median favored the candidate
and paired wins were three out of five.

This cross-host test uses virtualized storage on Atlas. The
[Pi 5 native NVMe repeat and scale measurements](../2026-11-30-kv-one-inode-repeat-scale/README.md)
remain separate. The candidate's recovery tests cover explicitly
modeled cuts and its physical power-loss check remains open.

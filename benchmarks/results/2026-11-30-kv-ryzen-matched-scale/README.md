# Matched durable KV at 8.192 million keys on RyzenServer

This RyzenServer x86-64 guest uses ext4 on virtio storage. Each
case writes 8,192,000 distinct keys with sixteen clients, 512
atomic batches per client and 1,000 keys per batch. The three
rotated rounds completed all **15 cases and verified 122,880,000
exact key/value pairs** on reopen or Redis restart.

The two EMDA binaries are the [current and compact builds tested on
Atlas](../2026-11-30-kv-current-compact-location/README.md).
Both use the preallocated Store with the independent boundary.
The baseline represents the current engine in `09363e10`. The
candidate adds the in-memory location patch to `9bcc7e91`, which
has the same engine sources. The runner checked both transferred
binary digests against the Atlas measurements before testing.

SQLite 3.54.1 used WAL/FULL and a 15-second busy timeout.
LMDB 1.0.2 synchronized data and metadata. Redis 8.12.0
used AOF with `appendfsync always` over loopback TCP.
Embedded engines and the Redis client used CPUs 0–1. The Redis
server used CPUs 2–3. CPU and peak RSS include setup and reopen
for embedded engines and the Redis client. The Redis server
CPU covers the write interval.

Current EMDA completed at **1,025,313 keys/s**, 2.64× SQLite,
3.45× LMDB and 2.34× the Redis TCP fixture, by median completion
window. It led all three competitors in all paired completion
and batch p99 comparisons. SQLite led all paired batch p50
comparisons and used 23.85 MiB peak RSS. Current EMDA reached
1,203.27 MiB. The experimental compact candidate reached
1,062,784 keys/s and 1,119.90 MiB, with 30.886 ms pooled p99
versus 35.493 ms for current EMDA.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | EMDA control | 15.520 / 27.848 / 35.493 | 7.990 | 1,025,313 | 13.936 | 1203.27 | — |
| 16 | SQLite | 4.792 / 83.861 / 748.094 | 21.100 | 388,245 | 10.091 | 23.85 | — |
| 16 | LMDB | 52.665 / 119.290 / 144.817 | 27.527 | 297,599 | 11.777 | 1160.80 | — |
| 16 | Redis TCP client | 36.071 / 50.199 / 61.580 | 18.675 | 438,664 | 25.486 | 54.52 | 14.956 / 1060.14 |
| 16 | EMDA candidate | 14.753 / 22.375 / 30.886 | 7.708 | 1,062,784 | 13.347 | 1119.90 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 16 | SQLite | 0/3 | 3/3 | 3/3 | +10,060.85 | -12,578.95 |
| 16 | LMDB | 3/3 | 3/3 | 3/3 | -37,911.25 | -19,818.94 |
| 16 | Redis TCP client | 3/3 | 3/3 | 3/3 | -21,250.73 | -10,581.14 |

[Verified results](summary.json) ·
[Exact samples, binary pins and reproduction commands](raw-results.tar.gz).

## RyzenServer single-key latency

Five more rotated rounds used the same binaries, storage settings
and CPU assignments at three and sixteen clients. Each client
wrote 1,000 distinct keys and immediately verified them. All
**50 cases verified 475,000 exact pairs** after reopening.

Current EMDA led every paired completion and write p99 against
all three competitors at both client counts. SQLite led three
of five current EMDA write medians at three clients and all
five at sixteen. Compact locations increased the current
EMDA pooled write median at both client counts on this host.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA control | 0.243 / 0.396 / 0.520 | 0.273 | 10,980 | 0.073 | 4.52 | — |
| 3 | SQLite | 0.233 / 0.976 / 1.404 | 1.334 | 2,248 | 0.136 | 5.75 | — |
| 3 | LMDB | 0.466 / 2.844 / 7.972 | 1.223 | 2,454 | 0.238 | 20.55 | — |
| 3 | Redis TCP client | 1.182 / 2.050 / 2.712 | 2.085 | 1,439 | 0.960 | 35.40 | 0.212 / 30.21 |
| 3 | EMDA candidate | 0.261 / 0.405 / 0.515 | 0.287 | 10,441 | 0.078 | 4.37 | — |
| 16 | SQLite | 0.198 / 0.795 / 1.243 | 5.189 | 3,083 | 0.593 | 10.97 | — |
| 16 | LMDB | 5.269 / 16.538 / 40.576 | 6.884 | 2,324 | 1.095 | 26.88 | — |
| 16 | Redis TCP client | 1.489 / 2.441 / 3.202 | 2.978 | 5,373 | 2.740 | 44.10 | 0.450 / 31.29 |
| 16 | EMDA candidate | 0.338 / 0.533 / 0.790 | 0.373 | 42,882 | 0.203 | 9.11 | — |
| 16 | EMDA control | 0.324 / 0.517 / 0.764 | 0.353 | 45,307 | 0.189 | 9.60 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 3 | SQLite | 1/5 | 5/5 | 5/5 | +25.80 | -1,092.81 |
| 3 | LMDB | 5/5 | 5/5 | 5/5 | -212.60 | -936.76 |
| 3 | Redis TCP client | 5/5 | 5/5 | 5/5 | -968.73 | -1,815.88 |
| 16 | SQLite | 0/5 | 5/5 | 5/5 | +160.16 | -4,816.24 |
| 16 | LMDB | 5/5 | 5/5 | 5/5 | -4,887.03 | -6,506.39 |
| 16 | Redis TCP client | 5/5 | 5/5 | 5/5 | -1,106.11 | -2,634.02 |

[Single-key summary](mixed-summary.json) · [Exact single-key samples](raw-mixed.tar.gz).

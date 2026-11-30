# Durable KV at 32,768,000 keys on RyzenServer

Sixteen clients each write 2,048 atomic batches of 1,000
distinct 64-byte values. Each iteration verifies every key
after reopening the Store, SQLite or LMDB fixture, or
restarting the Redis process. This runs three rotated rounds
per engine on x86-64 ext4 on a virtio volume.

EMDA uses its preallocated Store with independently synchronized
log and commit boundary. SQLite 3.54.1 uses WAL/FULL and a
15-second busy wait. LMDB 1.0.2 synchronizes data and metadata.
Redis 8.12.0 uses AOF `appendfsync always` over loopback TCP.
EMDA, SQLite, LMDB and the Redis client use CPUs 0–1. The Redis
server uses CPUs 2–3. CPU and peak RSS cover setup through
reopen verification for embedded engines and the Redis client.
Redis server CPU covers the write window.

The Rust fixture compiled both EMDA and SQLite from the recorded
revision with an overlay raising the benchmark key limit from
20 million to 40 million. The Python runners use the same limit.
The patch changes only fixture admission. The SQLite amalgamation
matches the publisher's SHA3-256 and the executable reports 3.54.1.
The same four engines ran at a smaller tier in the
[16,384,000-key report](../2026-11-30-kv-packed-ryzen-16m/README.md).
That run used older binaries and ran at a different time.

All **12 successful cases verified 393,216,000 exact pairs**.
Redis's first attempt was killed by its 2 GiB container memory
limit. The rerun used an 8 GiB container, retained the three
verified embedded cases, and kept Redis's image, CPU placement,
AOF policy, and workload. All three successful Redis cases used
the 8 GiB limit. The raw archive includes the kernel OOM record
and the verified prefix from the failed attempt.

## Latency, throughput, and resources

Aggregate percentiles pool the successful samples. CPU, RSS and
elapsed windows use medians across rounds.

| Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| EMDA preallocated | 18.080 / 30.061 / 36.847 | 39.960 | 820,018 | 62.350 | 2,531.40 | — |
| SQLite | 2.905 / 84.666 / 1,037.672 | 91.496 | 358,136 | 45.698 | 34.21 | — |
| LMDB | 49.133 / 119.024 / 151.572 | 107.537 | 304,715 | 56.888 | 4,726.87 | — |
| Redis TCP | 46.372 / 72.358 / 84.687 | 95.796 | 342,059 | 129.517 | 56.35 | 86.892 / 4,162.31 |

| Opponent | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (ms) | Paired p99 delta (ms) | Paired completion delta (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLite | 0/3 | 3/3 | 3/3 | +16.323 | -1,000.157 | -50.153 |
| LMDB | 3/3 | 3/3 | 3/3 | -27.877 | -117.581 | -66.193 |
| Redis TCP | 3/3 | 3/3 | 3/3 | -28.100 | -47.977 | -56.147 |

EMDA reached **820,018 keys/s**, 2.29× SQLite, 2.69× LMDB, and
2.40× Redis TCP. It led every paired completion and p99.
SQLite won all three batch write medians and had the lowest
peak process RSS at 34.21 MiB. EMDA used 2,531.40 MiB peak RSS
versus 4,726.87 MiB for LMDB and 4,162.31 MiB for the Redis
server. SQLite also used less whole-process CPU than EMDA
and verified its reopened dataset in a median 3.616 s versus
EMDA's 22.647 s. The reopen checks compare every key and value.

Relative to the separate 16,384,000-key RyzenServer run with
the packed build, EMDA throughput was 27% lower and peak RSS
was about 1.95× as high. The larger run establishes that the
preallocated Store can complete this fixture while retaining both durable
syncs. The cross-run difference also includes build and host
timing variation. The outstanding SQLite concurrent single-key
medians are tracked in the
[separate Pi workload](../2026-11-30-kv-current-refresh-mixed/README.md).

## Release sources

Stable release versions verified on 2026-11-30.

- SQLite 3.54.1. The download page lists the amalgamation checksum. [SQLite downloads](https://www.sqlite.org/download.html)
- LMDB 1.0.2. The change log still listed 1.0.3 as Engineering. [LMDB change log](https://github.com/openldap/openldap/blob/master/libraries/liblmdb/CHANGES)
- Redis 8.12.0 is the general availability release. [Redis 8.12.0 release](https://github.com/redis/redis/releases/tag/8.12.0)

[Verified summary](summary.json) · [Raw samples, logs, and replay](raw-results.tar.gz)

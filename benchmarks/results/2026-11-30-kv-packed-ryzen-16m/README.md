# Durable KV at 16,384,000 keys on RyzenServer

RyzenServer x86-64 uses ext4 on virtio storage. Each case used
sixteen concurrent clients, 1,024 atomic batches per client and
1,000 distinct keys per batch. Over three rotated rounds, all
**15 cases verified 245,760,000 exact key/value pairs** on
reopen or Redis restart.

The two EMDA binaries use preallocated Store with independently
synchronized log and commit boundary. Their digests match the
[Atlas build](../2026-11-30-kv-packed-current/README.md).
The control is the engine at `46e95ba1`. The packed build uses
the in-memory index later adopted in `55d5381d`.

SQLite 3.54.1 used WAL/FULL and a 15-second busy timeout.
LMDB 1.0.2 synchronized data and metadata. EMDA, SQLite, LMDB
and the Redis client used CPUs 0–1. Redis 8.12.0 used AOF with
`appendfsync always` over loopback TCP and server CPUs 2–3.
CPU and peak RSS include setup through verification for embedded
engines and the Redis client. Redis server CPU covers the write
interval.

The packed build reached **1,122,501 keys/s**, up 15.9% over
the current control in this rotation. Median peak RSS fell
from 2,604 to 1,301 MiB and whole-process CPU from 29.52
to 24.56 s. Median reopen and exact verification fell from
11.539 to 9.666 s. The packed build led its control and each
of the three competitors in all paired completion and p99
measurements. SQLite led the write median in every round
and used 28.79 MiB median peak RSS. This is a 1,000-key batch
comparison. The concurrent single-key median gaps are tracked
in the [pinned Pi match](../2026-11-30-kv-packed-current/README.md#pinned-single-key-comparison-on-pi-5).

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | EMDA control | 16.460 / 25.863 / 31.439 | 16.910 | 968,888 | 29.521 | 2604.27 | — |
| 16 | SQLite | 2.292 / 58.157 / 837.971 | 38.155 | 429,402 | 20.419 | 28.79 | — |
| 16 | LMDB | 40.180 / 96.995 / 118.640 | 40.070 | 408,887 | 23.375 | 2375.03 | — |
| 16 | Redis TCP client | 36.515 / 58.687 / 67.964 | 39.448 | 415,330 | 52.430 | 55.46 | 33.603 / 2061.29 |
| 16 | EMDA candidate | 13.694 / 19.900 / 28.834 | 14.596 | 1,122,501 | 24.564 | 1301.09 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 16 | SQLite | 0/3 | 3/3 | 3/3 | +10,860.96 | -24,657.67 |
| 16 | LMDB | 3/3 | 3/3 | 3/3 | -24,885.80 | -26,571.98 |
| 16 | Redis TCP client | 3/3 | 3/3 | 3/3 | -23,379.91 | -25,041.76 |

[Verified measurements](summary.json) ·
[Paired differences between EMDA builds](paired.json) ·
[Exact samples, pinned hashes and reproduction commands](raw-results.tar.gz).

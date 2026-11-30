# Current durable KV batch build on Pi 5 at 4,096,000 keys

This matrix rebuilt the release benchmark from `9c096a10`
after the service point-operation and timed blind-batch changes.
The preallocated Store still waits for independent log and
boundary synchronization. The prior packed control is the
[tracked Pi benchmark artifact](../2026-11-30-kv-packed-current/README.md).
The command labels that control by the later adoption commit
`55d5381d`. Its pinned binary was built from `3eb520b1` with
the archived packed-index overlay.

Pi 5 used native NVMe ext4. Embedded EMDA, SQLite 3.54.1 and
LMDB 1.0.2 used CPUs 0–1. SQLite used WAL/FULL and a 15-second
busy timeout. LMDB synchronized data and metadata. Redis 8.12.0
used loopback TCP and AOF `appendfsync always`, with its client
on CPUs 0–1 and server on CPUs 2–3. The
[authenticated TLS service test](../2026-11-30-kv-tls-services-fixed/README.md)
reports different transport conditions separately.

Sixteen clients each submitted 256 atomic batches of 1,000
keys. Three rotated rounds reached **4,096,000 keys per case**.
All 15 cases verified **61,440,000 exact reopened pairs**. CPU
and peak RSS cover setup through verification for embedded
engines and the Redis client. Redis server CPU covers the
timed window. Nineteen storage and quota tests passed before
the optimized benchmark was built.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | EMDA prior packed | 20.150 / 27.561 / 37.029 | 5.336 | 767,634 | 9.383 | 399.58 | — |
| 16 | SQLite | 2.792 / 9.003 / 140.409 | 12.890 | 317,759 | 7.455 | 16.69 | — |
| 16 | LMDB | 50.063 / 112.660 / 154.113 | 13.629 | 300,528 | 8.778 | 584.48 | — |
| 16 | Redis TCP client | 53.297 / 99.948 / 139.229 | 14.913 | 274,661 | 28.160 | 51.75 | 10.054 / 525.28 |
| 16 | EMDA current | 20.113 / 27.169 / 32.797 | 5.256 | 779,350 | 9.312 | 394.92 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 16 | SQLite | 0/3 | 3/3 | 3/3 | +17,288.10 | -7,635.43 |
| 16 | LMDB | 3/3 | 3/3 | 3/3 | -30,235.24 | -8,390.48 |
| 16 | Redis TCP client | 3/3 | 3/3 | 3/3 | -33,211.18 | -9,642.84 |

The current build completed all paired workloads before all
three competitors and led batch write p99 in every pair.
SQLite retained every paired batch median. Relative to the
prior packed build, the current build reached 779,350 rather
than 767,634 keys/s. Paired completion improved by a median
65.81 ms and paired p99 by 3.31 ms, with three wins each.
Paired batch write p50 rose 18.72 µs, with one win in three.
This repeat establishes current-build performance on this
fixture; it does not isolate any code change as the cause.

[Timing summary](summary.json) · [Build pairs](paired-builds.json) ·
[Raw measurements and replay](raw-results.tar.gz)

# Current durable single-key KV on Pi 5

This native NVMe ext4 fixture uses seven rotated rounds at one,
three, and sixteen clients. Each client durably writes 1,000
distinct 64-byte values and reads each one back immediately.
The current EMDA executable was rebuilt at `9c096a10` and uses
the preallocated Store with independent log and boundary syncs.
The prior packed binary is identified by adoption commit
`55d5381d` and was built from `3eb520b1` with the archived
[packed index patch](../2026-11-30-kv-packed-current/README.md).

EMDA, SQLite 3.54.1, and LMDB 1.0.2 ran embedded on CPUs 0–1.
SQLite used WAL/FULL and a 15-second busy timeout. LMDB synchronized
data and metadata. Redis 8.12.0 used AOF `appendfsync always` over
loopback TCP, with its client on CPUs 0–1 and server on CPUs 2–3.
Process CPU and peak RSS cover setup through exact reopen verification.
Redis server CPU covers the timed window. The [TLS service results](../2026-11-30-kv-tls-services-fixed/README.md)
cover authenticated network requests in a separate fixture.

All **105 cases verified 700,000 exact key/value pairs** after
reopening or restarting Redis. SQLite hit its lock timeout once
in sixteen-client round 2 and twice in round 7. Each retry used the
same settings and binaries, kept all validated cases, and started
the failed case with a fresh fixture. Failed attempts are archived
and excluded from latency statistics.

The current build led completion in all paired runs against all
three competitors. At sixteen clients it completed in 0.637 s,
versus 10.110 s for SQLite. SQLite led the paired write median by
22.60 µs at three clients and 88.72 µs at sixteen. EMDA led
SQLite's write p99 in six and five of seven rounds respectively.
The sixteen-client pooled p95 was 1.823 ms for EMDA and 1.294 ms
for SQLite.

At sixteen clients the median ratio between the slowest and fastest
client's summed timed operations was 1.005 for EMDA and 9.797 for
SQLite. At three clients it was 1.001 and 2.201. This ratio uses
each client's summed request durations rather than an elapsed
time between thread start and finish. It describes this fixture.

Against the prior packed binary, the current build improved the
paired median write p50 by 0.72, 4.70 and 2.33 µs at one, three and
sixteen clients. Paired completion improved by 1.62 and 7.20 ms at
one and three clients and rose by 2.91 ms at sixteen. At sixteen
clients median peak RSS was 6.78 MiB versus 7.09 MiB. The repeat
establishes current-build performance on this fixture without
isolating individual code changes.

## Writes, completion, and resources

Percentiles pool the successful request samples in each cell.
Paired wins compare each round separately.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA prior packed | 0.475 / 0.510 / 0.792 | 0.483 | 2,069 | 0.040 | 3.03 | — |
| 1 | SQLite | 1.092 / 1.234 / 1.900 | 0.992 | 1,008 | 0.041 | 4.42 | — |
| 1 | LMDB | 0.999 / 1.222 / 1.871 | 1.022 | 979 | 0.144 | 18.17 | — |
| 1 | Redis TCP client | 1.186 / 1.490 / 2.723 | 1.425 | 702 | 0.583 | 31.70 | 0.093 / 25.19 |
| 1 | EMDA current | 0.473 / 0.489 / 0.504 | 0.483 | 2,070 | 0.038 | 3.02 | — |
| 3 | SQLite | 0.476 / 1.233 / 1.915 | 2.212 | 1,356 | 0.109 | 5.11 | — |
| 3 | LMDB | 3.027 / 5.652 / 7.113 | 3.113 | 964 | 0.279 | 18.83 | — |
| 3 | Redis TCP client | 2.098 / 2.629 / 4.013 | 3.090 | 971 | 1.072 | 33.05 | 0.187 / 25.48 |
| 3 | EMDA current | 0.487 / 0.594 / 1.381 | 0.508 | 5,900 | 0.065 | 3.55 | — |
| 3 | EMDA prior packed | 0.494 / 0.709 / 1.726 | 0.513 | 5,844 | 0.069 | 3.53 | — |
| 16 | LMDB | 16.483 / 35.862 / 48.295 | 16.808 | 952 | 1.348 | 24.78 | — |
| 16 | Redis TCP client | 2.850 / 6.232 / 9.229 | 5.716 | 2,799 | 4.870 | 41.31 | 0.688 / 27.31 |
| 16 | EMDA current | 0.566 / 1.823 / 2.321 | 0.637 | 25,121 | 0.189 | 6.78 | — |
| 16 | EMDA prior packed | 0.566 / 1.889 / 2.346 | 0.632 | 25,316 | 0.190 | 7.09 | — |
| 16 | SQLite | 0.468 / 1.294 / 2.341 | 10.110 | 1,583 | 0.600 | 9.59 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | SQLite | 7/7 | 7/7 | 7/7 | -618.02 | -519.41 |
| 1 | LMDB | 7/7 | 7/7 | 7/7 | -523.20 | -546.66 |
| 1 | Redis TCP client | 7/7 | 7/7 | 7/7 | -702.11 | -941.60 |
| 3 | SQLite | 1/7 | 6/7 | 7/7 | +22.60 | -1,725.03 |
| 3 | LMDB | 7/7 | 7/7 | 7/7 | -2,533.14 | -2,586.88 |
| 3 | Redis TCP client | 7/7 | 7/7 | 7/7 | -1,608.70 | -2,581.31 |
| 16 | SQLite | 0/7 | 5/7 | 7/7 | +88.72 | -9,460.05 |
| 16 | LMDB | 7/7 | 7/7 | 7/7 | -15,848.81 | -16,135.01 |
| 16 | Redis TCP client | 7/7 | 7/7 | 7/7 | -2,132.94 | -5,073.36 |

## Immediate point reads

| Clients | Engine | Read p50 / p95 / p99 (µs) |
| ---: | --- | ---: |
| 1 | EMDA prior packed | 1.39 / 3.09 / 4.78 |
| 1 | SQLite | 4.93 / 15.96 / 21.76 |
| 1 | LMDB | 2.48 / 18.07 / 20.44 |
| 1 | Redis TCP client | 117.50 / 265.09 / 472.79 |
| 1 | EMDA current | 1.41 / 1.70 / 2.59 |
| 3 | SQLite | 4.46 / 8.80 / 20.94 |
| 3 | LMDB | 4.48 / 12.19 / 21.70 |
| 3 | Redis TCP client | 1,174.59 / 2,501.76 / 3,485.35 |
| 3 | EMDA current | 1.50 / 2.24 / 4.65 |
| 3 | EMDA prior packed | 1.57 / 2.54 / 5.59 |
| 16 | LMDB | 4.22 / 16.89 / 21.72 |
| 16 | Redis TCP client | 2,844.30 / 6,224.79 / 9,320.30 |
| 16 | EMDA current | 1.37 / 19.05 / 36.30 |
| 16 | EMDA prior packed | 1.35 / 17.22 / 36.24 |
| 16 | SQLite | 4.80 / 7.82 / 15.80 |

[Timing summary](summary.json) · [Build pairs](paired-builds.json) ·
[Raw measurements and replay](raw-results.tar.gz)

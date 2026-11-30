# Pinned durable KV after contiguous batch recovery

This matches the engine at `46e95ba1` with its predecessor
`09363e10` and the pinned competing engines on Pi 5 NVMe ext4.
Both EMDA builds use preallocated Store with an independently
synchronized commit boundary. SQLite 3.54.1 used WAL/FULL and
a 15-second busy timeout. LMDB 1.0.2 synchronized data and
metadata. Redis 8.12.0 used AOF with `appendfsync always` over
loopback TCP. Embedded engines and clients used CPUs 0–1.
Redis server used CPUs 2–3.

## 4,096,000-key batch comparison

Sixteen clients each wrote 256 atomic groups of 1,000 keys in
three rotated rounds. **All 15 cases verified 61,440,000 exact
key/value pairs** on reopen or Redis restart.

Current EMDA reached 683,392 keys/s, up 1.4% from the prior
build, and reduced full-process CPU in all three pairs. It led
all competitor completion comparisons, and its paired p99
led LMDB and Redis in every round and SQLite in two of three.
SQLite led all paired write medians. Current EMDA peak RSS
was lower than prior EMDA in two of three pairs, while the
median of its three peaks increased from 652.83 to 702.03 MiB.
The current binary reported a 4.535 s median to reopen and
verify the whole dataset.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | Prior EMDA | 23.636 / 29.403 / 36.962 | 6.080 | 673,639 | 11.021 | 652.83 | — |
| 16 | SQLite | 2.787 / 8.385 / 136.883 | 13.034 | 314,251 | 7.405 | 12.53 | — |
| 16 | LMDB | 50.365 / 108.190 / 148.261 | 13.488 | 303,680 | 8.771 | 604.42 | — |
| 16 | Redis TCP client | 53.593 / 101.248 / 135.842 | 15.022 | 272,667 | 28.069 | 51.70 | 10.327 / 528.09 |
| 16 | Current EMDA | 23.493 / 30.718 / 37.079 | 5.994 | 683,392 | 10.683 | 702.03 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 16 | SQLite | 0/3 | 2/3 | 3/3 | +20,729.06 | -6,924.93 |
| 16 | LMDB | 3/3 | 3/3 | 3/3 | -27,289.19 | -7,545.80 |
| 16 | Redis TCP client | 3/3 | 3/3 | 3/3 | -30,235.76 | -8,941.66 |

Embedded and client CPU and RSS cover setup through verification.
Redis server CPU covers the measured write interval.
[Verified measurements](scale-summary.json) ·
[Paired differences versus prior EMDA](scale-paired.json) ·
[Exact samples and reproduction commands](raw-scale.tar.gz).

## Single-key comparison

Seven rotated rounds at one, three and sixteen clients used
1,000 distinct writes and immediate reads per client. SQLite
reached its busy timeout twice at the same sixteen-client
case. The runner retained the verified 82-case prefix and
finished the original rotation with unchanged settings.
**All 105 cases verified 700,000 exact key/value pairs**.

Current EMDA led every paired completion against all three
competitors. It also led every single-client paired write
median. SQLite led six of seven current EMDA write medians
at three clients and all seven at sixteen. The median of the
paired write p50 differences was +28.22 µs at three clients
and +103.89 µs at sixteen. Against prior EMDA the current
build reduced median paired p50 by 7.02 and 11.18 µs at
those client counts. Both SQLite median targets remain open.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Prior EMDA | 0.479 / 0.546 / 0.674 | 0.488 | 2,048 | 0.046 | 3.08 | — |
| 1 | SQLite | 1.090 / 1.355 / 2.787 | 1.016 | 984 | 0.049 | 4.38 | — |
| 1 | LMDB | 1.000 / 1.212 / 2.016 | 1.067 | 937 | 0.144 | 18.12 | — |
| 1 | Redis TCP client | 1.187 / 1.295 / 1.628 | 1.314 | 761 | 0.598 | 31.64 | 0.075 / 25.20 |
| 1 | Current EMDA | 0.479 / 0.510 / 0.606 | 0.490 | 2,043 | 0.040 | 3.08 | — |
| 3 | SQLite | 0.472 / 1.198 / 1.465 | 2.205 | 1,360 | 0.117 | 5.06 | — |
| 3 | LMDB | 3.039 / 5.638 / 8.603 | 3.205 | 936 | 0.332 | 18.80 | — |
| 3 | Redis TCP client | 2.099 / 2.731 / 6.133 | 3.341 | 898 | 1.122 | 32.97 | 0.223 / 25.52 |
| 3 | Current EMDA | 0.497 / 0.626 / 0.929 | 0.513 | 5,846 | 0.082 | 3.83 | — |
| 3 | Prior EMDA | 0.497 / 0.634 / 0.815 | 0.508 | 5,906 | 0.068 | 3.88 | — |
| 16 | LMDB | 16.479 / 36.445 / 47.423 | 17.064 | 938 | 1.529 | 25.77 | — |
| 16 | Redis TCP client | 2.592 / 4.719 / 10.474 | 5.695 | 2,809 | 5.012 | 41.80 | 0.741 / 27.38 |
| 16 | Current EMDA | 0.565 / 0.682 / 1.464 | 0.591 | 27,066 | 0.205 | 9.08 | — |
| 16 | Prior EMDA | 0.572 / 0.826 / 2.195 | 0.608 | 26,329 | 0.203 | 9.03 | — |
| 16 | SQLite | 0.462 / 1.149 / 1.829 | 10.239 | 1,563 | 0.594 | 10.14 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | SQLite | 7/7 | 7/7 | 7/7 | -612.96 | -519.29 |
| 1 | LMDB | 7/7 | 7/7 | 7/7 | -523.41 | -577.66 |
| 1 | Redis TCP client | 7/7 | 7/7 | 7/7 | -710.33 | -826.70 |
| 3 | SQLite | 1/7 | 5/7 | 7/7 | +28.22 | -1,689.41 |
| 3 | LMDB | 7/7 | 7/7 | 7/7 | -2,532.95 | -2,661.28 |
| 3 | Redis TCP client | 7/7 | 7/7 | 7/7 | -1,611.35 | -2,789.74 |
| 16 | SQLite | 0/7 | 4/7 | 7/7 | +103.89 | -9,585.19 |
| 16 | LMDB | 7/7 | 7/7 | 7/7 | -15,827.51 | -16,477.17 |
| 16 | Redis TCP client | 7/7 | 7/7 | 7/7 | -2,011.74 | -5,096.73 |

[Verified single-key results](mixed-summary.json) ·
[Paired differences versus prior EMDA](mixed-paired.json) ·
[Exact cases, original prefix and retry logs](raw-mixed.tar.gz).

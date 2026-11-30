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

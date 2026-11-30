# Durable single-key KV on RyzenServer

The RyzenServer x86-64 VM used ext4 on virtio. Each client wrote
1,000 distinct 64-byte values and read each one back immediately.
Five rotated rounds at each client count produced **75 cases
and 500,000 exact key/value pairs** verified after reopening the
store or restarting Redis.

EMDA used the preallocated Store with independent log and
boundary syncs. The control was built at `46e95ba1`. The candidate
uses the packed index later adopted in `55d5381d`. Both digests
match the [RyzenServer large-batch run](../2026-11-30-kv-packed-ryzen-16m/README.md).
SQLite 3.54.1 used WAL/FULL and a 15-second busy timeout.
LMDB 1.0.2 synchronized data and metadata. Those three engines
ran embedded on CPUs 0–1. Redis 8.12.0 used loopback TCP with AOF
and `appendfsync always`. Its client used CPUs 0–1 and its server
used CPUs 2–3. Process CPU and RSS cover setup through verification.
Redis server CPU covers the timed window.

Packed EMDA led every paired completion and write p99. At 16
clients its median window was 424 ms versus 5,471 ms for SQLite,
7,401 ms for LMDB and 3,759 ms for Redis. SQLite still led the
write median in all rounds at 3 and 16 clients, by paired medians
of 32.32 µs and 191.93 µs. The same two targets remain open in
the [matched Pi run](../2026-11-30-kv-packed-current/README.md#pinned-single-key-comparison-on-pi-5).

The packed build used 8.02 MiB peak process RSS at 16 clients
versus 9.61 MiB for the control. Its 16-client completion
was 5.0% longer, and pooled p50 and p99 were 6.3% and 8.7%
higher. At one client the packed build completed earlier than
the control in all five paired rounds.

| Clients | Engine | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 214.66 / 393.58 / 514.86 | 0.83 / 5.38 / 11.38 | 216.53 | 4,618 | 0.035 | 3.82 | — |
| 1 | SQLite | 749.66 / 1198.39 / 1562.60 | 4.15 / 12.50 / 22.51 | 692.16 | 1,445 | 0.064 | 5.00 | — |
| 1 | LMDB | 373.10 / 649.98 / 1376.39 | 2.69 / 8.42 / 17.16 | 414.13 | 2,415 | 0.107 | 19.76 | — |
| 1 | Redis TCP client | 850.54 / 1392.09 / 1912.54 | 128.76 / 275.02 / 399.14 | 1,044.40 | 957 | 0.613 | 34.12 | 0.100 / 30.16 |
| 1 | EMDA candidate | 202.56 / 339.42 / 431.57 | 0.75 / 5.04 / 9.22 | 208.64 | 4,793 | 0.033 | 3.77 | — |
| 3 | SQLite | 224.03 / 991.07 / 1335.23 | 2.81 / 10.62 / 17.06 | 1,265.13 | 2,371 | 0.141 | 5.71 | — |
| 3 | LMDB | 798.52 / 2907.25 / 6674.95 | 2.49 / 8.10 / 16.12 | 1,294.35 | 2,318 | 0.243 | 20.67 | — |
| 3 | Redis TCP client | 1281.93 / 2220.40 / 2924.52 | 787.28 / 1916.31 / 2452.05 | 2,159.83 | 1,389 | 1.008 | 35.47 | 0.237 / 30.18 |
| 3 | EMDA candidate | 272.91 / 426.86 / 547.67 | 1.04 / 5.02 / 8.39 | 290.12 | 10,341 | 0.075 | 4.17 | — |
| 3 | EMDA control | 270.85 / 431.56 / 569.02 | 1.03 / 5.35 / 9.50 | 287.59 | 10,431 | 0.077 | 4.59 | — |
| 16 | LMDB | 3928.52 / 20280.23 / 53699.48 | 3.19 / 9.17 / 19.35 | 7,401.17 | 2,162 | 1.255 | 26.78 | — |
| 16 | Redis TCP client | 1781.27 / 2821.85 / 3745.30 | 1768.27 / 2807.55 / 3735.72 | 3,759.09 | 4,256 | 3.233 | 44.10 | 0.600 / 31.24 |
| 16 | EMDA candidate | 399.50 / 668.54 / 1004.15 | 0.96 / 3.67 / 10.46 | 423.72 | 37,761 | 0.209 | 8.02 | — |
| 16 | EMDA control | 375.86 / 600.96 / 923.51 | 0.96 / 3.46 / 9.87 | 403.50 | 39,653 | 0.208 | 9.61 | — |
| 16 | SQLite | 217.53 / 910.99 / 1311.92 | 3.04 / 11.26 / 18.35 | 5,470.95 | 2,925 | 0.686 | 10.88 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | SQLite | 5/5 | 5/5 | 5/5 | -513.98 | -460.95 |
| 1 | LMDB | 5/5 | 5/5 | 5/5 | -154.50 | -186.64 |
| 1 | Redis TCP client | 5/5 | 5/5 | 5/5 | -641.22 | -796.51 |
| 3 | SQLite | 0/5 | 5/5 | 5/5 | +32.32 | -963.74 |
| 3 | LMDB | 5/5 | 5/5 | 5/5 | -696.42 | -987.40 |
| 3 | Redis TCP client | 5/5 | 5/5 | 5/5 | -1,026.46 | -1,872.97 |
| 16 | SQLite | 0/5 | 5/5 | 5/5 | +191.93 | -5,106.07 |
| 16 | LMDB | 5/5 | 5/5 | 5/5 | -4,936.94 | -6,982.12 |
| 16 | Redis TCP client | 5/5 | 5/5 | 5/5 | -1,354.15 | -3,285.99 |

[Summary](summary.json) · [Packed versus control pairs](paired-control.json)
· [Raw samples, verification and replay commands](raw-results.tar.gz)

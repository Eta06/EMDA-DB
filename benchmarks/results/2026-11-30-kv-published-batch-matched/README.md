# Matched durable KV after encoded batch publication

The Pi 5 NVMe ext4 fixture compares the code in `09363e10`
with its pre-change build and pinned SQLite 3.54.1, LMDB 1.0.2,
and Redis 8.12.0. Each client durably wrote and immediately
read back 1,000 distinct keys. The two EMDA builds used the
preallocated Store and synchronized the log and independent
commit boundary before acknowledgment. This single-key workload
does not exercise the new batch preparation path.

EMDA, SQLite and LMDB ran embedded on CPUs 0–1. SQLite used
WAL/FULL and a fifteen-second busy timeout. LMDB synchronized
data and metadata. Redis used loopback TCP, AOF and appendfsync
always. Its server used CPUs 2–3. Process CPU and RSS cover
setup through exact reopen or restart verification. Redis server
CPU covers the timed interval.

One SQLite run reached its busy timeout at sixteen clients.
The runner preserved and revalidated the first 66 completed
cases and resumed with the same settings and binary hashes.
All 75 completed cases verified 500,000 exact key/value pairs.
The logs and original prefix are retained.

## Original target results

| Target | EMDA candidate | Closest competitor | Paired wins against all three |
| --- | ---: | ---: | ---: |
| Single-client write p50 | 0.478 ms | LMDB 1.000 ms | 5/5 |
| Single-client completion | 0.486 s | SQLite 1.013 s | 5/5 |
| Three-client write p50 | 0.492 ms | SQLite 0.494 ms | 3/5 |
| Sixteen-client write p50 | 0.578 ms | SQLite 0.468 ms | 0/5 |

The candidate completed every paired workload ahead of all
three competitors. The three-client median was competitive in
this rotation and lost two paired rounds against SQLite.
The corresponding sixteen-client write median lost all five.
These are the remaining two targets for consistent wins.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.484 / 0.498 / 0.523 | 0.493 | 2,028 | 0.039 | 3.06 | — |
| 1 | SQLite | 1.097 / 1.253 / 1.979 | 1.013 | 988 | 0.046 | 4.38 | — |
| 1 | LMDB | 1.000 / 1.055 / 1.706 | 1.024 | 976 | 0.130 | 18.08 | — |
| 1 | Redis TCP client | 1.198 / 1.685 / 5.043 | 1.424 | 702 | 0.609 | 31.59 | 0.101 / 25.17 |
| 1 | EMDA candidate | 0.478 / 0.598 / 0.878 | 0.486 | 2,057 | 0.039 | 3.08 | — |
| 3 | SQLite | 0.494 / 1.185 / 1.337 | 2.227 | 1,347 | 0.111 | 5.06 | — |
| 3 | LMDB | 3.053 / 5.735 / 8.543 | 3.222 | 931 | 0.358 | 18.78 | — |
| 3 | Redis TCP client | 2.114 / 2.718 / 7.107 | 3.353 | 895 | 1.092 | 32.94 | 0.222 / 25.48 |
| 3 | EMDA candidate | 0.492 / 0.651 / 1.019 | 0.520 | 5,766 | 0.067 | 3.88 | — |
| 3 | EMDA control | 0.488 / 0.510 / 0.567 | 0.499 | 6,016 | 0.066 | 3.89 | — |
| 16 | LMDB | 16.694 / 70.353 / 214.878 | 17.084 | 937 | 1.472 | 25.22 | — |
| 16 | Redis TCP client | 3.209 / 7.137 / 11.266 | 6.207 | 2,578 | 5.132 | 41.75 | 0.812 / 27.33 |
| 16 | EMDA candidate | 0.578 / 1.920 / 2.748 | 0.598 | 26,759 | 0.210 | 9.08 | — |
| 16 | EMDA control | 0.579 / 2.175 / 2.843 | 0.620 | 25,817 | 0.220 | 9.05 | — |
| 16 | SQLite | 0.468 / 1.691 / 3.306 | 10.337 | 1,548 | 0.635 | 10.14 | — |

| Clients | Opponent | Write median wins | Write p99 wins | Completion wins | Paired p50 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | SQLite | 5/5 | 4/5 | 5/5 | -617.31 | -535.17 |
| 1 | LMDB | 5/5 | 3/5 | 5/5 | -520.85 | -533.04 |
| 1 | Redis TCP client | 5/5 | 4/5 | 5/5 | -704.78 | -950.45 |
| 3 | SQLite | 3/5 | 3/5 | 5/5 | -9.73 | -1,734.26 |
| 3 | LMDB | 5/5 | 5/5 | 5/5 | -2,535.46 | -2,717.63 |
| 3 | Redis TCP client | 5/5 | 5/5 | 5/5 | -1,619.44 | -2,862.38 |
| 16 | SQLite | 0/5 | 3/5 | 5/5 | +98.69 | -9,696.14 |
| 16 | LMDB | 5/5 | 5/5 | 5/5 | -15,934.60 | -16,519.78 |
| 16 | Redis TCP client | 5/5 | 5/5 | 5/5 | -2,216.86 | -5,643.10 |

[Summary with read latencies and paired deltas](summary.json) · [Raw results and runner](raw-results.tar.gz)

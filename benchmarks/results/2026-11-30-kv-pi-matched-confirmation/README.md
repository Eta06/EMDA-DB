# Pi 5 confirmation of the screened durable KV policy

This confirmation used a fresh rotation with the previously selected
policy. The [separate screening matrix](../2026-11-30-kv-pi-queue-screen/README.md)
records its selection and exact binary digest. All 75 cases verified
500,000 exact reopened key/value pairs. Every request writes a single
durable key then checks its value.

EMDA used the preallocated Store and waited for both independent
file syncs. SQLite 3.54.1 used WAL/FULL and a 15-second lock wait.
LMDB 1.0.2 synchronized data and metadata and ran embedded with EMDA
and SQLite on CPUs 0–1. Redis 8.12.0 used loopback TCP and AOF
with `appendfsync=always`, with its server on CPUs 2–3. The
process CPU and peak RSS include setup and reopen. Redis server
CPU covers the timed window.

The first rotation retained 70 validated cases. Local log capture
ended when the Mac disk filled, so the cause of the first failed
SQLite case is unknown. The remaining five cases resumed with the
same binary hashes, settings and rotation order on the Pi. The
driver verified the prefix before reuse.

Screened mode **both**.

The candidate finished ahead of all three competitors in every
paired round at all three client counts. It reproduced both
single-client leads. At three clients the pooled write median was
3.3% lower than SQLite's and the candidate led in two of five
paired rounds. At sixteen clients SQLite led in all five rounds.
The candidate finished the sixteen-client window in 0.575 s
versus 0.588 s for the control, with lower CPU and higher peak RSS.
Pooled write p99 rose from 1.009 to 1.993 ms, reversing the
screening result. The candidate remains experimental.

| Clients | Target | EMDA candidate (ms) | Closest competitor (ms) | Paired wins |
| ---: | --- | ---: | --- | ---: |
| 1 | p50 | 0.474 | LMDB 1.000 | 5/5 |
| 1 | completion | 483.694 | SQLite 985.654 | 5/5 |
| 3 | p50 | 0.485 | SQLite 0.501 | 2/5 |
| 16 | p50 | 0.563 | SQLite 0.464 | 0/5 |

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.475 / 0.495 / 0.519 | 0.485 | 2,061 | 0.039 | 3.09 | — |
| 1 | EMDA candidate | 0.474 / 0.493 / 0.553 | 0.484 | 2,067 | 0.039 | 3.09 | — |
| 1 | SQLite | 1.091 / 1.369 / 3.345 | 0.986 | 1,015 | 0.043 | 4.39 | — |
| 1 | LMDB | 1.000 / 1.205 / 1.853 | 1.032 | 969 | 0.129 | 18.20 | — |
| 1 | Redis TCP client | 1.191 / 1.446 / 3.424 | 1.303 | 768 | 0.628 | 31.70 | 0.076 / 24.88 |
| 3 | EMDA control | 0.492 / 0.633 / 0.973 | 0.508 | 5,905 | 0.069 | 3.89 | — |
| 3 | EMDA candidate | 0.485 / 0.504 / 0.535 | 0.492 | 6,102 | 0.065 | 3.94 | — |
| 3 | SQLite | 0.501 / 1.284 / 1.948 | 2.339 | 1,283 | 0.152 | 5.08 | — |
| 3 | LMDB | 3.031 / 5.489 / 8.388 | 3.139 | 956 | 0.323 | 18.88 | — |
| 3 | Redis TCP client | 2.091 / 2.754 / 6.250 | 3.343 | 897 | 1.103 | 33.03 | 0.232 / 25.19 |
| 16 | EMDA control | 0.580 / 0.665 / 1.009 | 0.588 | 27,222 | 0.208 | 9.11 | — |
| 16 | EMDA candidate | 0.563 / 1.823 / 1.993 | 0.575 | 27,825 | 0.194 | 9.36 | — |
| 16 | SQLite | 0.464 / 1.135 / 1.406 | 10.296 | 1,554 | 0.634 | 10.16 | — |
| 16 | LMDB | 16.386 / 57.325 / 115.895 | 16.969 | 943 | 1.425 | 25.33 | — |
| 16 | Redis TCP client | 2.703 / 6.557 / 12.102 | 5.792 | 2,762 | 4.984 | 41.75 | 0.757 / 27.02 |

Each row below summarizes per-client write medians. For each
round, the fastest and slowest medians are taken across clients.
The table then reports the median across rounds for each
endpoint and its ratio.

| Clients | Engine | Fastest client p50 (ms) | Slowest client p50 (ms) | Spread |
| ---: | --- | ---: | ---: | ---: |
| 3 | EMDA candidate | 0.483 | 0.483 | 1.00× |
| 3 | EMDA control | 0.490 | 0.491 | 1.00× |
| 3 | LMDB | 3.017 | 3.034 | 1.01× |
| 3 | Redis TCP client | 1.381 | 2.132 | 1.56× |
| 3 | SQLite | 0.458 | 1.090 | 2.38× |
| 16 | EMDA candidate | 0.558 | 0.562 | 1.01× |
| 16 | EMDA control | 0.575 | 0.577 | 1.00× |
| 16 | LMDB | 16.197 | 16.452 | 1.02× |
| 16 | Redis TCP client | 2.562 | 2.636 | 1.02× |
| 16 | SQLite | 0.451 | 1.080 | 2.38× |

[Summary](summary.json) includes read latency and paired round
counts. The [raw archive](raw-results.tar.gz) retains the original
samples and selection inputs. The candidate passed
[697 storage and transaction tests](../2026-11-30-kv-pi-queue-screen/README.md).

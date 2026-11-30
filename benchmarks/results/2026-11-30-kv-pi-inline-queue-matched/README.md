# Pi matched durable KV with inline queue keys

This Raspberry Pi 5 NVMe ext4 fixture compared the inline queue
keys with the prior preallocated control and three pinned engines.
All 75 cases verified 500,000 exact reopened key/value pairs.
Each client wrote 1,000 distinct keys and immediately checked
the value after each durable write.

EMDA used the preallocated Store and waited for both independent
file syncs. SQLite 3.54.1 used WAL/FULL and a 15-second lock wait.
LMDB 1.0.2 synchronized data and metadata and ran embedded with EMDA
and SQLite on CPUs 0–1. Redis 8.12.0 used loopback TCP and AOF
with `appendfsync=always`, with its server on CPUs 2–3. Process
CPU and peak RSS include setup through reopen verification.
Redis server CPU covers the timed window.

The first attempt stopped at the final sixteen-client SQLite case
with `SQLITE_BUSY` after its configured 15-second lock wait. The
runner verified and reused the first 70 cases, then completed
the five remaining cases with the same binaries, lock wait and
rotation order. Both run logs are in the archive.

The inline queue candidate led both single-client targets in
all five paired rounds. At three clients, it led SQLite in three
rounds and trailed by 0.259 µs in the pooled write median. Its
three-client p99 rose from 0.557 to 1.052 ms relative to the EMDA
control, reversing the tail gain in the earlier EMDA-only run.
At sixteen clients, the candidate's write median fell from 0.593
to 0.559 ms and pooled p99 rose from 1.523 to 1.975 ms against
the EMDA control. SQLite led the sixteen-client write median in
all five rounds. The candidate finished each paired workload
ahead of the three competitors at all client counts.
[EMDA-only queue and scale comparison](../2026-11-30-kv-pi-inline-queue/README.md)

| Clients | Target | EMDA candidate (ms) | Closest competitor (ms) | Paired wins |
| ---: | --- | ---: | --- | ---: |
| 1 | p50 | 0.473 | LMDB 0.999 | 5/5 |
| 1 | completion | 487.931 | SQLite 975.443 | 5/5 |
| 3 | p50 | 0.490 | SQLite 0.490 | 3/5 |
| 16 | p50 | 0.559 | SQLite 0.464 | 0/5 |

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.479 / 0.496 / 0.540 | 0.489 | 2,046 | 0.039 | 3.08 | — |
| 1 | EMDA candidate | 0.473 / 0.572 / 0.600 | 0.488 | 2,049 | 0.039 | 2.98 | — |
| 1 | SQLite | 1.086 / 1.296 / 1.593 | 0.975 | 1,025 | 0.037 | 4.39 | — |
| 1 | LMDB | 0.999 / 1.177 / 1.745 | 1.019 | 982 | 0.116 | 18.02 | — |
| 1 | Redis TCP client | 1.205 / 1.826 / 5.440 | 1.717 | 582 | 0.643 | 31.55 | 0.113 / 25.05 |
| 3 | EMDA control | 0.489 / 0.513 / 0.557 | 0.502 | 5,981 | 0.066 | 3.84 | — |
| 3 | EMDA candidate | 0.490 / 0.632 / 1.052 | 0.513 | 5,849 | 0.066 | 3.53 | — |
| 3 | SQLite | 0.490 / 1.182 / 1.589 | 2.282 | 1,314 | 0.123 | 5.08 | — |
| 3 | LMDB | 3.052 / 5.734 / 8.650 | 3.210 | 935 | 0.342 | 18.73 | — |
| 3 | Redis TCP client | 2.114 / 2.770 / 6.252 | 3.320 | 904 | 1.138 | 32.91 | 0.235 / 25.38 |
| 16 | EMDA control | 0.593 / 0.897 / 1.523 | 0.588 | 27,205 | 0.208 | 9.09 | — |
| 16 | EMDA candidate | 0.559 / 1.899 / 1.975 | 0.616 | 25,953 | 0.222 | 6.78 | — |
| 16 | SQLite | 0.464 / 1.159 / 2.479 | 10.250 | 1,561 | 0.608 | 10.12 | — |
| 16 | LMDB | 16.454 / 35.452 / 51.520 | 16.989 | 942 | 1.418 | 24.95 | — |
| 16 | Redis TCP client | 2.733 / 6.909 / 15.961 | 5.654 | 2,830 | 5.009 | 41.78 | 0.721 / 27.19 |

Each row below summarizes per-client write medians. For each
round, the fastest and slowest medians are taken across clients.
The table reports the median across rounds for each endpoint
and its ratio.

| Clients | Engine | Fastest client p50 (ms) | Slowest client p50 (ms) | Spread |
| ---: | --- | ---: | ---: | ---: |
| 3 | EMDA candidate | 0.490 | 0.490 | 1.00× |
| 3 | EMDA control | 0.489 | 0.489 | 1.00× |
| 3 | LMDB | 3.011 | 3.080 | 1.02× |
| 3 | Redis TCP client | 1.992 | 2.160 | 1.06× |
| 3 | SQLite | 0.459 | 1.083 | 2.36× |
| 16 | EMDA candidate | 0.556 | 0.560 | 1.01× |
| 16 | EMDA control | 0.581 | 0.583 | 1.01× |
| 16 | LMDB | 16.277 | 16.577 | 1.02× |
| 16 | Redis TCP client | 2.533 | 2.599 | 1.03× |
| 16 | SQLite | 0.453 | 1.103 | 2.43× |

[Summary](summary.json) includes read latency and paired round
counts. The [raw archive](raw-results.tar.gz) retains both sets
of samples and the exact invocation.

# Equal-budget CPU placement for durable KV on Pi 5

This trial compared CPUs 0–1 and 2–3 on the same Raspberry
Pi 5 NVMe ext4 filesystem. The device queue map assigned a
separate hardware context to each of the four CPUs. The
hardware queue map and interrupt counts were captured before
the run. Only the benchmark processes' CPU affinity changed.

Each engine used the same executable at both placements.
EMDA used the packed index in the preallocated Store and
waited for independent log and commit-boundary syncs. SQLite
3.54.1 ran embedded with WAL/FULL and a 15-second busy timeout.
All clients issued 1,000 single-key writes with immediate
readback. The four conditions ran in seven rotated rounds
at three and at sixteen concurrent clients.

Reopen verified **532,000 exact key/value pairs across
56 cases**. Percentiles pool each cell's samples. Window
and resource columns are medians across rounds. CPU and peak
RSS include setup through exact reopen verification.

| Clients | Engine and CPUs | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA 0–1 | 496.61 / 536.89 / 836.07 | 1.50 / 3.19 / 4.35 | 519.30 | 5,777 | 0.068 | 3.55 |
| 3 | EMDA 2–3 | 498.74 / 535.28 / 689.00 | 1.50 / 3.06 / 4.56 | 515.97 | 5,814 | 0.068 | 3.55 |
| 3 | SQLite 0–1 | 476.78 / 1,187.20 / 1,448.16 | 4.37 / 9.59 / 15.72 | 2,232.35 | 1,344 | 0.117 | 5.11 |
| 3 | SQLite 2–3 | 473.87 / 1,176.81 / 1,516.70 | 4.54 / 9.72 / 15.17 | 2,219.99 | 1,351 | 0.098 | 5.11 |
| 16 | EMDA 0–1 | 560.61 / 636.92 / 914.81 | 1.46 / 15.41 / 38.02 | 573.08 | 27,919 | 0.192 | 7.09 |
| 16 | EMDA 2–3 | 572.72 / 687.81 / 1,603.77 | 1.43 / 6.70 / 35.74 | 618.61 | 25,864 | 0.217 | 7.09 |
| 16 | SQLite 0–1 | 463.68 / 1,136.13 / 2,389.18 | 4.39 / 8.93 / 14.20 | 10,168.75 | 1,573 | 0.552 | 10.12 |
| 16 | SQLite 2–3 | 463.80 / 1,128.50 / 1,361.14 | 4.37 / 9.02 / 14.28 | 10,182.22 | 1,571 | 0.552 | 10.12 |

| Clients | Variant | Reference | Paired p50 / p99 change (µs) | Paired window change (ms) | p50 / p99 / window wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | EMDA 0–1 | SQLite 0–1 | +14.61 / -712.46 | -1,732.11 | 1/7 / 6/7 / 7/7 |
| 3 | EMDA 2–3 | SQLite 2–3 | +24.35 / -646.98 | -1,709.73 | 1/7 / 6/7 / 7/7 |
| 3 | EMDA 2–3 | EMDA 0–1 | +4.70 / -93.24 | -3.33 | 2/7 / 4/7 / 4/7 |
| 3 | SQLite 2–3 | SQLite 0–1 | +0.85 / -41.00 | -35.58 | 3/7 / 4/7 / 4/7 |
| 16 | EMDA 0–1 | SQLite 0–1 | +98.61 / -511.96 | -9,578.50 | 0/7 / 6/7 / 7/7 |
| 16 | EMDA 2–3 | SQLite 2–3 | +112.50 / -38.91 | -9,590.28 | 0/7 / 4/7 / 7/7 |
| 16 | EMDA 2–3 | EMDA 0–1 | +17.91 / +583.59 | +51.40 | 2/7 / 2/7 / 2/7 |
| 16 | SQLite 2–3 | SQLite 0–1 | +0.31 / -27.17 | -43.01 | 3/7 / 4/7 / 4/7 |

On 2–3, EMDA's paired write median rose 4.70 µs at three
clients and 17.91 µs at sixteen. At sixteen the paired p99
rose 583.59 µs and the completion window rose 51.40 ms.
EMDA led every paired completion against SQLite on both
placements. SQLite led six of seven paired write medians at
three clients and all seven at sixteen on both placements.

In round seven at sixteen clients, SQLite on CPUs 0–1 reached
its configured busy timeout. The runner retained and validated
the 54 finished cases, then reran the last two in the same
order with the same binaries, timeout and affinities. The
archive carries the failed attempt and the exact retained
prefix. Resource and timing tables use verified cases.

These results quantify run-to-run and placement variation on
this host. They do not attribute the variation to any
particular queue or interrupt handler. The two-CPU placement
change did not close either concurrent write-median target.
The [two-versus-four CPU experiment](../2026-11-30-kv-pi-core-budget/README.md)
varied the CPU count and is a separate comparison.

[Summary and paired measurements](summary.json) · [Raw samples and replay](raw-results.tar.gz)

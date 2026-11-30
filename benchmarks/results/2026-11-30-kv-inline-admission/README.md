# Combined admission for small durable KV writes

The experimental one-inode Store reserves queue capacity and
then reacquires the coordinator mutex to enqueue each record.
This trial retains the guard between those operations for a
single encoded record of at most 4 KiB. Preparation happens
under that guard in the combined mode. Large and atomic batch
records still take the existing path, with preparation outside
the mutex. This trial leaves group collection, sync and
publication ordering unchanged.

Both EMDA modes use the same executable on Pi 5 NVMe ext4.
The fixture uses CPUs 0–1, nine rotated rounds at three and
sixteen clients, and 1,000 distinct writes per client with
immediate readback. The pinned embedded SQLite binary is
3.54.1 with WAL/FULL and a 15-second busy timeout.
All 54 cases reopened and verified 513,000 exact pairs.
Warnings-denied all-target Clippy passed. The trial ran 92
storage, quota, wake and transition checks across both settings.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | inline | 466.07 / 489.42 / 583.11 | 1.33 / 1.67 / 3.43 | 481.56 | 6,230 | 0.052 | 3.47 |
| 3 | combined | 467.65 / 505.96 / 567.76 | 1.39 / 2.22 / 4.33 | 475.24 | 6,313 | 0.051 | 3.47 |
| 3 | sqlite | 467.44 / 1172.63 / 1298.38 | 4.35 / 7.67 / 15.93 | 2,177.72 | 1,378 | 0.104 | 5.06 |
| 16 | inline | 541.28 / 705.39 / 1144.57 | 1.33 / 4.65 / 26.41 | 554.33 | 28,864 | 0.179 | 7.17 |
| 16 | combined | 537.24 / 608.13 / 744.91 | 1.30 / 3.91 / 25.65 | 553.33 | 28,916 | 0.177 | 7.17 |
| 16 | sqlite | 462.59 / 1155.35 / 1653.57 | 4.39 / 8.33 / 16.05 | 9,904.81 | 1,615 | 0.534 | 9.62 |

| Clients | Combined against | Write p50 wins | Write p99 wins | Read p95 wins | Completion wins | Median paired write p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 3 | inline | 5/9 | 4/9 | 5/9 | 6/9 | -1.76 |
| 3 | sqlite | 6/9 | 9/9 | 9/9 | 9/9 | -0.94 |
| 16 | inline | 3/9 | 5/9 | 5/9 | 5/9 | +1.76 |
| 16 | sqlite | 1/9 | 9/9 | 8/9 | 9/9 | +73.52 |

The combined mode lowered pooled sixteen-client write p99
from 1,145 to 745 µs. It led in five of nine paired rounds,
where the median paired difference was only 12.76 µs. Its
sixteen-client write p50 beat the inline control in three
rounds and SQLite in one. At three clients the combined
candidate led SQLite in six rounds, with a median paired
difference below 1 µs and a slightly higher pooled p50.
It finished ahead of SQLite in every round at both client
counts. The observed changes do not establish a repeatable
median advantage over the inline control.

[Summary and paired deltas](summary.json) · [Raw results and source](raw-results.tar.gz) ·
[Single-file layout](../2026-11-30-kv-one-inode/README.md)

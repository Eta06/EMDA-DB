# Private completion waits for smaller durable KV groups

This probe varies the minimum previous group size for the
existing private completion wait. The control starts at
four requests. Two modes start at two or three. All EMDA
runs use one executable with the packed index from
`55d5381d`. The checkout includes the feature-gated
source corrections from `49c5dfbd`. Log and boundary
synchronization and index publication gates are unchanged.

On Pi 5 NVMe ext4, all processes used CPUs 0–1. Eleven
rotations at three clients and seven at sixteen each
performed 1,000 distinct single-key writes and readbacks
per client. Embedded SQLite 3.54.1 used WAL/FULL and a
15-second busy timeout. All **72 cases verified 580,000
exact key/value pairs** on reopen. Warnings-denied
all-target Clippy and 72 test invocations passed, including
completion and failure wake tests under each new threshold.

At sixteen clients, the threshold of two reduced the paired
write median by 9.91 µs versus the current threshold, with
six wins in seven rounds. Its pooled p99 increased from
1,062 to 1,120 µs. It led three of seven paired completion
windows. SQLite led every sixteen-client write median.
At three clients, both thresholds trailed SQLite on the
median of paired differences. All EMDA modes completed
every case ahead of SQLite. The engine retains its current
threshold.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA current | 488.41 / 577.44 / 735.65 | 1.41 / 3.89 / 6.76 | 500.78 | 5,991 | 0.065 | 3.52 |
| 3 | private from 2 | 490.83 / 624.39 / 818.42 | 1.43 / 3.85 / 8.02 | 497.30 | 6,033 | 0.064 | 3.52 |
| 3 | private from 3 | 489.26 / 527.44 / 796.91 | 1.44 / 2.61 / 4.06 | 493.62 | 6,078 | 0.065 | 3.50 |
| 3 | SQLite | 485.22 / 1207.68 / 1671.07 | 4.30 / 14.55 / 23.61 | 2,211.53 | 1,357 | 0.125 | 5.06 |
| 16 | EMDA current | 563.59 / 708.37 / 1062.13 | 1.48 / 15.69 / 37.93 | 573.25 | 27,911 | 0.191 | 7.17 |
| 16 | private from 2 | 548.33 / 649.98 / 1120.37 | 1.33 / 16.98 / 34.61 | 563.52 | 28,393 | 0.191 | 7.17 |
| 16 | private from 3 | 562.28 / 680.26 / 1263.53 | 1.48 / 13.87 / 38.67 | 603.30 | 26,521 | 0.218 | 6.77 |
| 16 | SQLite | 457.63 / 1142.46 / 1462.48 | 4.33 / 13.37 / 21.67 | 10,196.46 | 1,569 | 0.611 | 10.14 |

| Clients | Mode | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | EMDA current | SQLite | 3/11 | 10/11 | 11/11 | +19.50 |
| 3 | private from 2 | EMDA current | 3/11 | 5/11 | 3/11 | +3.50 |
| 3 | private from 2 | SQLite | 4/11 | 9/11 | 11/11 | +21.00 |
| 3 | private from 3 | EMDA current | 6/11 | 6/11 | 7/11 | -2.74 |
| 3 | private from 3 | SQLite | 3/11 | 10/11 | 11/11 | +19.98 |
| 16 | EMDA current | SQLite | 0/7 | 6/7 | 7/7 | +101.76 |
| 16 | private from 2 | EMDA current | 6/7 | 3/7 | 3/7 | -9.91 |
| 16 | private from 2 | SQLite | 0/7 | 5/7 | 7/7 | +91.85 |
| 16 | private from 3 | EMDA current | 3/7 | 2/7 | 2/7 | +0.46 |
| 16 | private from 3 | SQLite | 0/7 | 5/7 | 7/7 | +110.93 |

Percentiles in the first table pool request samples across
rotations. The second table uses paired measurements within
each rotation. CPU and peak RSS cover setup and reopen.

[Verified measurements](summary.json) ·
[Exact samples, source, build log and replay scripts](raw-results.tar.gz).

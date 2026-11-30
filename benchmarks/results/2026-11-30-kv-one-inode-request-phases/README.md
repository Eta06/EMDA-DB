# Request phases for the one-inode KV boundary

Seven rotated rounds on Pi 5 NVMe ext4 and CPUs 0–1 used
the same EMDA binary for one-inode and parallel two-inode
variants, with phase collection disabled and enabled.
All 35 cases used sixteen clients and 1,000 distinct keys
per client, each with a read immediately after durable write.
The pinned SQLite 3.54.1 WAL/FULL binary used a 15-second
busy timeout. All cases verified 560,000 exact reopened pairs.

Each trace joins a write to admission-to-append queue time,
append and preparation, synchronization, index publication and
the remaining time. The remaining time spans both before
admission and after the measured publication point. Collection
overlaps the queue. Traces include all 224,000 expected keys.
Probe logging occurred after the timed workload and contributes
to process CPU and memory measurements.

The same-binary unprobed inline mode lowered pooled write p50
from 565.8 to 532.4 µs and won all seven paired rounds against
parallel EMDA. SQLite's 461.5 µs pooled median led inline in
all seven rounds. The unprobed inline mode completed in 543 ms
versus 10,028 ms for SQLite, and its write p99 was 613.7 µs
versus 1,222.4 µs for SQLite.

The measured inline synchronization median was 450.5 µs
versus 478.4 µs for the parallel two-file path. The inline
queue and outside medians were 24.6 and 39.0 µs respectively.
About 99.1% of instrumented inline requests were committed
in groups of sixteen. Subtracting the measured queue and outside
intervals from each request yields an arithmetic p50 of
465.4 µs for inline and 493.3 µs for parallel. This calculation
preserves the original groups and storage intervals. A scheduling
change can alter both. The difference still motivates screening
alternatives in the storage path as well as in collection.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | parallel | 565.8 / 657.4 / 1097.0 | 1.4 / 12.4 / 36.2 | 599.40 | 26,693 | 0.209 | 6.83 |
| 16 | parallel-traced | 560.2 / 621.4 / 666.4 | 1.4 / 13.7 / 36.1 | 569.49 | 28,095 | 0.331 | 8.17 |
| 16 | inline | 532.4 / 585.9 / 613.7 | 1.3 / 6.1 / 26.2 | 543.12 | 29,459 | 0.175 | 7.55 |
| 16 | inline-traced | 533.4 / 594.0 / 696.8 | 1.3 / 6.9 / 26.6 | 548.23 | 29,185 | 0.311 | 8.48 |
| 16 | sqlite | 461.5 / 1119.7 / 1222.4 | 4.3 / 7.0 / 10.6 | 10028.19 | 1,596 | 0.525 | 10.14 |

| Layout | Requests | Queue p50 / p95 (µs) | Append p50 / p95 (µs) | Sync p50 / p95 (µs) | Publication p50 / p95 (µs) | Outside p50 / p95 (µs) | Collection p50 / p95 (µs) | Median sync share |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| inline-traced | all (112,000) | 24.6 / 47.0 | 7.1 / 12.2 | 450.5 / 469.4 | 6.5 / 12.3 | 39.0 / 102.2 | 38.7 / 55.0 | 85.0% |
| inline-traced | at-or-above-p95 (5,606) | 30.0 / 457.0 | 10.9 / 24.1 | 468.6 / 925.9 | 9.3 / 20.9 | 97.5 / 173.5 | 54.0 / 83.5 | 76.1% |
| parallel-traced | all (112,000) | 24.6 / 47.1 | 7.3 / 11.1 | 478.4 / 497.0 | 6.7 / 11.5 | 38.7 / 102.1 | 39.7 / 54.9 | 85.7% |
| parallel-traced | at-or-above-p95 (5,601) | 23.1 / 97.7 | 8.9 / 14.1 | 489.1 / 796.0 | 8.8 / 16.1 | 108.5 / 150.0 | 53.5 / 78.7 | 75.9% |

[Summary and round medians](summary.json) · [Raw samples and source recipe](raw-results.tar.gz)

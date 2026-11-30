# Repeat locally encoded KV batch publication on Pi 5

This repeats the [Atlas experiment](../2026-11-30-kv-encoded-batch-locations/README.md)
on native NVMe ext4 with CPUs 0–1. Both EMDA modes use the
same compact short-key binary and the independent log and
commit-boundary syncs. Encoded reuses child ranges and lengths
from the local encoder. The replay parser remains in use for
stored data. SQLite is the pinned embedded 3.54.1 build with
WAL/FULL and a fifteen-second busy timeout.

The five rotations measured single-key writes with immediate
readback and sixteen-client batches of 1,000 keys. Every large
case wrote 4,096,000 keys. All 45 cases verified 61,725,000 exact
pairs after reopening. Warnings-denied all-target Clippy and
50 checks passed, including atomic batch semantics, read-set
isolation and independent-witness recovery. Tests also compared
the published offsets and checksums against the full decoder.
CPU and RSS cover setup through verification.

| Workload | Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | decode | 504.00 / 648.42 / 1,070.59 | 1.85 / 5.50 / 8.22 | 517.68 | 5,795 | 0.095 | 3.47 |
| mixed | 3 | encoded | 492.70 / 516.24 / 615.28 | 1.52 / 2.41 / 3.63 | 505.20 | 5,938 | 0.064 | 3.52 |
| mixed | 3 | sqlite | 473.65 / 1,297.61 / 1,744.35 | 4.52 / 16.43 / 23.54 | 2,261.11 | 1,327 | 0.142 | 5.06 |
| mixed | 16 | decode | 565.29 / 747.91 / 1,193.22 | 1.33 / 9.91 / 34.69 | 577.54 | 27,704 | 0.194 | 6.77 |
| mixed | 16 | encoded | 556.42 / 671.79 / 1,772.00 | 1.33 / 12.46 / 35.05 | 575.93 | 27,781 | 0.192 | 7.62 |
| mixed | 16 | sqlite | 461.31 / 1,125.61 / 1,389.55 | 4.32 / 15.30 / 21.87 | 10,106.97 | 1,583 | 0.604 | 10.14 |
| batch-4m | 16 | decode | 24,902.37 / 32,096.37 / 40,153.61 | — | 6,512.29 | 628,965 | 11.712 | 377.70 |
| batch-4m | 16 | encoded | 24,494.42 / 33,380.81 / 41,382.05 | — | 6,409.70 | 639,032 | 11.652 | 369.88 |
| batch-4m | 16 | sqlite | 2,787.49 / 11,042.75 / 433,462.66 | — | 12,836.62 | 319,087 | 7.465 | 16.69 |

| Workload | Clients | Encoded against | p50 wins | p99 wins | Completion wins | CPU wins | Peak RSS wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | decode | 4/5 | 3/5 | 4/5 | 4/5 | 0/5 |
| mixed | 3 | sqlite | 1/5 | 5/5 | 5/5 | 5/5 | 5/5 |
| mixed | 16 | decode | 4/5 | 2/5 | 3/5 | 3/5 | 0/5 |
| mixed | 16 | sqlite | 0/5 | 3/5 | 5/5 | 5/5 | 5/5 |
| batch-4m | 16 | decode | 5/5 | 1/5 | 4/5 | 3/5 | 3/5 |
| batch-4m | 16 | sqlite | 0/5 | 5/5 | 5/5 | 0/5 | 0/5 |

The encoded mode reduced the four-million-key batch p50 from
24.90 to 24.49 ms against the same executable's decode mode.
It won all five paired medians and four of five completion
windows. Pooled batch p99 rose from 40.15 to 41.38 ms and
was lower in only one pair. SQLite's batch p50 was 2.79 ms
and its p99 was 433.46 ms. EMDA completed all five paired
batch workloads sooner. Its peak RAM and process CPU were
higher than SQLite's at that scale.

The mixed controls use single-key operations, which do not
exercise encoded batch preparation. Their measured differences
give a check on workload variation. SQLite retained all five
sixteen-client write medians. The candidate still needs a
comparison that applies only this change to the current engine.

[Summary and paired deltas](summary.json) · [Raw results and source](raw-results.tar.gz)

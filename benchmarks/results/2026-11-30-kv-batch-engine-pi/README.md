# Native Pi comparison of encoded batch publication in the current engine

This repeats the [current-engine Aydin run](../2026-11-30-kv-batch-engine-aydinsvr/README.md)
on Pi 5 NVMe ext4 with the same baseline revision and patch.
The ordinary index type, independent commit boundary, log format
and sync protocol are shared by both builds. The candidate
prepares batch index locations from metadata already produced by
the local encoder. Stored records retain the replay parser and
checksum checks.

Five alternating rounds measured single-key mixed controls and
2,048,000-key workloads in atomic groups of 1,000. Each case
used CPUs 0–1. All 30 cases verified 20,670,000 exact pairs
after reopening. Warnings-denied all-target Clippy and 86
storage, transaction and recovery tests passed. CPU and RSS
include setup and reopen verification.
A macOS run on `882e77a9` also passed all 34 selected
atomic-batch, checkpoint-view and durable-witness tests.

| Workload | Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | baseline | 496.57 / 553.44 / 898.33 | 1.61 / 3.59 / 4.87 | 515.17 | 5,823 | 0.076 | 3.81 |
| mixed | 3 | candidate | 491.30 / 537.13 / 748.87 | 1.33 / 2.52 / 5.20 | 508.69 | 5,897 | 0.067 | 3.67 |
| mixed | 16 | baseline | 567.18 / 665.87 / 1,415.24 | 1.43 / 7.18 / 35.06 | 630.11 | 25,392 | 0.213 | 9.06 |
| mixed | 16 | candidate | 561.31 / 656.79 / 1,179.52 | 1.41 / 16.85 / 37.39 | 592.85 | 26,988 | 0.207 | 9.11 |
| batch-2m | 16 | baseline | 24,307.42 / 29,265.22 / 33,977.15 | — | 3,063.17 | 668,588 | 5.476 | 354.59 |
| batch-2m | 16 | candidate | 23,286.87 / 27,703.43 / 31,147.05 | — | 2,961.46 | 691,550 | 5.361 | 346.89 |

| Workload | Clients | Candidate against | p50 wins | p99 wins | Completion wins | CPU wins | Peak RSS wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | baseline | 3/5 | 3/5 | 3/5 | 5/5 | 4/5 |
| mixed | 16 | baseline | 3/5 | 4/5 | 3/5 | 1/5 | 1/5 |
| batch-2m | 16 | baseline | 5/5 | 3/5 | 5/5 | 5/5 | 4/5 |

At 2,048,000 keys the candidate improved pooled batch p50 by
4.2% and pooled p99 by 8.3%. It won all five paired medians
and completion windows, three paired p99s and four peak RSS
comparisons. Median throughput rose from 668,588 to 691,550
keys/s. Aydin measured a smaller batch median advantage and
a similar total window. The single-key controls do not exercise
the new batch path. The change does not establish either of
the remaining competitive single-key median targets.

[Summary and paired deltas](summary.json) · [Raw results and patch](raw-results.tar.gz)

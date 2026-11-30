# Reuse encoded child locations for KV batch publication

The candidate records each child value length alongside the
key range that the local DB02 encoder already emits. The
leader derives checked value offsets and calculates the value
checksums before publication. It reuses the locally generated
metadata for the write path. Recovery retains its full parser
and on-disk checksum verification. Log format, the pending
key set, publication order and both independent file syncs
are the same as the decode mode.

The three embedded builds ran on AtlasServer ext4 and CPUs 0–1
with the earlier compact short-key index. Decode and encoded
share one executable. Prior is the earlier compact-index binary.
Five rotations measured mixed single-key writes with immediate
readback at three and sixteen clients, and 4,096,000 keys in
atomic 1,000-key batches at sixteen clients. All 45 cases
verified 61,725,000 exact reopened key/value pairs.
Warnings-denied all-target Clippy and 50 checks passed.
During candidate tests the encoded locations and keys were
also checked against the current decoder. CPU and RSS include
setup and reopen verification.

| Workload | Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | prior | 633.05 / 895.46 / 1,323.09 | 4.31 / 9.59 / 17.53 | 666.62 | 4,500 | 0.171 | 4.07 |
| mixed | 3 | decode | 607.86 / 801.72 / 1,154.71 | 4.13 / 8.42 / 16.20 | 639.71 | 4,690 | 0.159 | 4.14 |
| mixed | 3 | encoded | 639.41 / 904.34 / 1,486.21 | 4.28 / 10.07 / 18.45 | 688.27 | 4,359 | 0.179 | 4.11 |
| mixed | 16 | prior | 825.65 / 1,745.79 / 2,321.39 | 1.79 / 8.61 / 27.62 | 956.33 | 16,731 | 0.466 | 7.99 |
| mixed | 16 | decode | 812.19 / 1,723.98 / 2,252.38 | 1.69 / 7.51 / 26.07 | 920.52 | 17,381 | 0.424 | 7.98 |
| mixed | 16 | encoded | 772.68 / 1,564.71 / 1,930.37 | 1.61 / 6.95 / 24.20 | 885.67 | 18,065 | 0.423 | 7.99 |
| batch-4m | 16 | prior | 26,597.39 / 39,357.27 / 45,973.32 | — | 6,626.97 | 618,080 | 13.913 | 363.31 |
| batch-4m | 16 | decode | 28,556.09 / 39,231.33 / 45,653.37 | — | 7,210.53 | 568,058 | 14.891 | 369.34 |
| batch-4m | 16 | encoded | 26,006.87 / 35,413.49 / 41,480.71 | — | 6,671.59 | 613,946 | 13.963 | 348.15 |

| Workload | Clients | Encoded against | p50 wins | p99 wins | Completion wins | CPU wins | Peak RSS wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | prior | 2/5 | 1/5 | 2/5 | 2/5 | 2/5 |
| mixed | 3 | decode | 1/5 | 1/5 | 0/5 | 1/5 | 2/5 |
| mixed | 16 | prior | 5/5 | 5/5 | 5/5 | 5/5 | 3/5 |
| mixed | 16 | decode | 3/5 | 3/5 | 3/5 | 3/5 | 2/5 |
| batch-4m | 16 | prior | 3/5 | 4/5 | 4/5 | 3/5 | 3/5 |
| batch-4m | 16 | decode | 5/5 | 4/5 | 5/5 | 5/5 | 4/5 |

For 4,096,000 keys, the candidate reduced pooled batch p50
from 28.56 to 26.01 ms and process CPU from 14.89 to 13.96 s
against the same-binary decode mode. It finished sooner in all
five paired rounds against that mode. Against the prior
binary, pooled batch p50 and p99 fell and completion won four
of five pairs. Median wall across the two sets was 6.67 s for
encoded and 6.63 s for prior.

Single-key controls do not exercise the change to batch
publication. The difference between their modes at both client
counts is evidence of measurement variation. A follow-up needs
to reproduce the batch effect across platforms before adoption.

[Summary and paired deltas](summary.json) · [Raw samples and source](raw-results.tar.gz)

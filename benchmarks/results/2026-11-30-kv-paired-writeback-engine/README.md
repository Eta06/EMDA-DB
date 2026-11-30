# Start both independent file writebacks in the KV commit path

This probe tracks the recently appended log range. After the
boundary write, it requests asynchronous writeback for the
log range and independent commit-boundary file. The normal
paired fdatasync still gates publication and acknowledgment.
The candidate uses the same durable file layout as tree. Both
modes share a binary, with the queue and buffer experiments
disabled. Prior uses the preceding independent-witness build.

The embedded comparison used native Pi 5 NVMe ext4 and CPUs 0–1.
Each of seven rotations at both client counts wrote and
immediately read 1,000 keys per client. SQLite 3.54.1 used
WAL/FULL and a 15-second busy timeout. All 56 cases verified
532,000 exact reopened pairs. Warnings-denied all-target Clippy
and 56 tests passed with writeback enabled. The last table
describes whole-device counts including setup and verification.
CPU and RSS also cover setup through reopen.
[Linux sync_file_range documentation](https://man7.org/linux/man-pages/man2/sync_file_range.2.html)

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 492.33 / 644.16 / 1021.53 | 1.59 / 5.96 / 7.76 | 498.22 | 6,021 | 0.067 | 3.50 |
| 3 | tree | 488.04 / 571.28 / 700.37 | 1.46 / 2.96 / 5.91 | 489.08 | 6,134 | 0.065 | 3.50 |
| 3 | writeback | 487.59 / 600.20 / 682.15 | 1.46 / 3.37 / 7.37 | 509.87 | 5,884 | 0.082 | 3.52 |
| 3 | sqlite | 495.37 / 1206.68 / 1621.35 | 4.54 / 16.82 / 23.28 | 2,278.25 | 1,317 | 0.145 | 5.06 |
| 16 | prior | 553.15 / 635.48 / 952.20 | 1.35 / 15.91 / 33.80 | 568.55 | 28,142 | 0.189 | 6.78 |
| 16 | tree | 549.63 / 607.04 / 715.85 | 1.31 / 15.37 / 33.76 | 567.71 | 28,183 | 0.189 | 6.77 |
| 16 | writeback | 567.76 / 837.72 / 2978.81 | 1.35 / 6.74 / 26.15 | 576.57 | 27,750 | 0.190 | 7.62 |
| 16 | sqlite | 463.33 / 1132.03 / 1397.81 | 4.35 / 16.02 / 21.87 | 10,207.24 | 1,568 | 0.609 | 10.14 |

| Clients | Writeback against | Write p50 wins | Write p99 wins | Completion wins | Median paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 3/7 | 3/7 | 3/7 | +5.67 |
| 3 | tree | 4/7 | 4/7 | 3/7 | -0.72 |
| 3 | sqlite | 2/7 | 7/7 | 7/7 | +29.85 |
| 16 | prior | 3/7 | 4/7 | 2/7 | +2.20 |
| 16 | tree | 3/7 | 1/7 | 2/7 | +4.22 |
| 16 | sqlite | 0/7 | 4/7 | 7/7 | +87.39 |

| Clients | Mode | Writes | 512-byte sectors written | Flushes | Flush time (ms) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 4,019 (4,018–4,088) | 21,176 (21,048–21,376) | 2,007 (2,007–2,041) | 620 (523–812) |
| 3 | tree | 4,022 (4,018–4,078) | 21,064 (21,040–21,280) | 2,009 (2,007–2,037) | 685 (534–791) |
| 3 | writeback | 4,018 (4,018–4,070) | 21,048 (21,032–21,232) | 2,007 (2,007–2,033) | 649 (571–724) |
| 3 | sqlite | 7,141 (7,097–7,231) | 107,928 (103,224–109,376) | 3,021 (3,019–3,028) | 1,263 (1,242–1,283) |
| 16 | prior | 4,030 (4,026–4,154) | 23,456 (23,440–24,000) | 2,013 (2,011–2,075) | 669 (643–695) |
| 16 | tree | 4,038 (4,022–4,054) | 23,496 (23,416–23,576) | 2,017 (2,009–2,024) | 665 (649–685) |
| 16 | writeback | 4,048 (4,026–4,306) | 23,560 (23,432–24,728) | 2,022 (2,011–2,147) | 642 (600–684) |
| 16 | sqlite | 35,446 (35,376–35,494) | 437,336 (430,776–446,856) | 16,102 (16,091–16,130) | 6,659 (6,635–6,678) |

The [file-level median gain](../2026-11-30-kv-pi-predrain/README.md)
did not carry over at sixteen clients. Against tree, the
candidate's pooled p50 increased from 549.63 to 567.76 µs,
p99 increased from 715.85 to 2,978.81 µs and paired p99 won
once in seven rounds. Read p95 fell from 15.37 to 6.74 µs.
The median number of physical flushes remained close.
SQLite won five of seven three-client write medians and all
seven sixteen-client medians while EMDA finished every
paired workload sooner. These results leave the candidate
experimental. Clean reopen and ordinary storage tests
do not establish physical interruption behavior for the hints.

[Summary and paired deltas](summary.json) · [Raw samples and source](raw-results.tar.gz)

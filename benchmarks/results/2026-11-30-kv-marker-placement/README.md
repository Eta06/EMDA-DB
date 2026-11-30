# Marker placement with independent durable syncs on Pi 5

This file-level screen tests whether repeatedly updating one page
in the independent boundary file is contributing to the remaining
durable point-write latency. The probe initializes both files and
synchronizes the fixture directory before measurement. Each group
appends synthetic 112-byte records and writes a 36-byte marker. It calls
independent, parallel `fdatasync` on both files and waits for both
successful results before measuring the next group.

The marker file contains 600 initialized 4 KiB pages in every case.
The probe writes at the start of one fixed page, cycles across eight
pages, or advances over all 600 pages. Each option runs seven rotated
rounds with groups of three and sixteen records. Both threads can run
on CPUs 0–1 on native Pi 5 NVMe ext4. All 42 cases verified 239,400
exact records and 25,200 marker slots after close and reopen, including
8,526 populated slots. Clean reopen checks the bytes written in this
screen. It does not test a new recovery policy or simulate power loss.

| Records/group | Marker pages used | Group p50 / p95 / p99 (µs) | Window (ms) | Groups/s | CPU (ms) | Peak RSS (MiB) | Paired p50 delta (µs) | p50 wins |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 1 | 461.81 / 483.19 / 495.98 | 284.85 | 2,106 | 20.82 | 15.72 | — | — |
| 3 | 8 | 467.37 / 487.69 / 510.26 | 284.03 | 2,112 | 25.82 | 15.72 | +4.98 | 1/7 |
| 3 | 600 | 469.04 / 495.52 / 539.98 | 285.83 | 2,099 | 30.01 | 15.72 | +8.68 | 0/7 |
| 16 | 1 | 463.78 / 486.74 / 510.13 | 281.96 | 2,128 | 24.64 | 16.22 | — | — |
| 16 | 8 | 467.17 / 485.52 / 490.78 | 283.04 | 2,120 | 24.60 | 16.22 | +4.72 | 3/7 |
| 16 | 600 | 465.59 / 487.67 / 511.78 | 282.40 | 2,125 | 24.71 | 16.22 | +1.17 | 2/7 |

Group percentiles pool successful samples. Paired deltas compare
individual round medians against the fixed page. CPU and peak RSS
cover setup through clean reopen and verification. All file operations
and verification ran in the same compiled program.

Spreading writes did not improve paired medians at either group size.
Eight pages had a lower pooled p99 at sixteen records but a higher
paired median and longer window. The screen provides no basis for
changing the production marker layout for the SQLite median targets.
Those targets still use the
[matched point workload](../2026-11-30-kv-current-refresh-mixed/README.md).

[Summary](summary.json) · [Raw samples, executable, and replay](raw-results.tar.gz)

# Independent-witness flat pending keys on Pi 5

This follows the [Atlas flat pending-key trial](../2026-11-30-kv-flat-pending-atlas/README.md)
on native Pi 5 NVMe ext4 and CPUs 0–1. Both log and commit boundary retain their
own files and synchronization. The prior mode uses the earlier executable.
Tree and flat modes share the new executable. Flat tracks up to 32 distinct
pending keys in a reusable vector and promotes to the tree on overflow.

Seven rotations ran at three and sixteen clients. Each client committed
1,000 distinct writes and checked immediate readback. The pinned embedded
SQLite 3.54.1 binary used WAL/FULL with a 15-second busy timeout. All 56
cases reopened and verified 532,000 exact pairs. Warnings-denied all-target
Clippy and 50 checks passed, including promotion, shared duplicate-key
tracking, independent witness recovery, limits and read-set isolation.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 490.28 / 511.61 / 552.02 | 1.43 / 1.91 / 3.61 | 496.53 | 6,042 | 0.065 | 3.52 |
| 3 | tree | 492.46 / 519.94 / 755.05 | 1.41 / 2.24 / 3.67 | 504.69 | 5,944 | 0.067 | 3.56 |
| 3 | flat | 488.22 / 515.57 / 570.98 | 1.43 / 2.35 / 3.70 | 501.08 | 5,987 | 0.066 | 3.58 |
| 3 | sqlite | 465.24 / 1185.74 / 1479.88 | 4.28 / 7.20 / 13.80 | 2,196.80 | 1,366 | 0.104 | 5.06 |
| 16 | prior | 570.48 / 655.54 / 891.85 | 1.59 / 18.11 / 40.04 | 587.66 | 27,227 | 0.216 | 7.17 |
| 16 | tree | 560.72 / 635.98 / 794.94 | 1.41 / 19.46 / 37.52 | 572.41 | 27,952 | 0.193 | 7.12 |
| 16 | flat | 562.92 / 641.68 / 948.74 | 1.41 / 5.22 / 33.41 | 589.18 | 27,156 | 0.189 | 7.62 |
| 16 | sqlite | 458.78 / 1110.11 / 1202.90 | 4.30 / 6.78 / 8.69 | 9,937.70 | 1,610 | 0.500 | 10.14 |

| Clients | Flat against | Write p50 wins | Write p99 wins | Completion wins | Median paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 4/7 | 3/7 | 2/7 | -3.78 |
| 3 | tree | 5/7 | 3/7 | 3/7 | -3.74 |
| 3 | sqlite | 0/7 | 7/7 | 7/7 | +21.59 |
| 16 | prior | 5/7 | 4/7 | 2/7 | -3.81 |
| 16 | tree | 3/7 | 4/7 | 3/7 | +1.35 |
| 16 | sqlite | 0/7 | 6/7 | 7/7 | +97.83 |

At three clients the flat mode improved the paired median versus the prior
binary by 3.78 µs, with four wins in seven. Its pooled p99 was 570.98 µs
versus 552.02 µs for the prior binary. The Atlas p99 gain did not replicate.
At sixteen clients the flat mode had higher pooled p50 and p99 than the
same-binary tree and a longer completion window. SQLite led every paired
write median at both client counts. Flat EMDA finished the full workload
ahead of SQLite in every round. The storage structure stays experimental.

[Summary and paired differences](summary.json) · [Raw results and source](raw-results.tar.gz)

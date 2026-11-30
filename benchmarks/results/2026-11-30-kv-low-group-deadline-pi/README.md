# Small commit-group collection delays on Pi 5

The probe varied the preallocated Store's 25 µs collection timeout
only when the previous small-write commit group had at most three
requests and the existing ready-wake path would wait to refill it.
It tested skipping that wait and deadlines of 5 and 12 µs. All EMDA
modes used one binary built from the revision in the archive and
preserved independent log and witness synchronization.

Seven rotated rounds at three and sixteen clients ran on Pi 5
NVMe ext4, pinned to CPUs 0 and 1. Each client issued 1,000 durable
single-key writes with immediate reads. The embedded SQLite
3.54.1 control used WAL, FULL and a 15 s busy timeout. All
**70 cases verified 665,000 exact pairs after reopening**.
Warnings-denied all-target Clippy and 71 test invocations passed,
including the same seven wake tests under each of the three settings.

The 12 µs deadline improved the paired EMDA write median by 3.56 µs
at three clients and 5.85 µs at sixteen. It raised three-client
pooled p99 from 673 to 808 µs and reduced sixteen-client pooled p99
from 1,048 to 806 µs. SQLite led write p50 in every paired round at
both client counts. The 12 µs configuration led SQLite on completion
in every round at both client counts. Skipping the wait raised
three-client pooled write p50 from 490 to 932 µs. The engine retains
the existing deadline.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | control | 490.24 / 532.29 / 673.24 | 1.50 / 2.31 / 4.76 | 504.70 | 5,944 | 0.069 | 3.88 |
| 3 | now | 932.20 / 995.59 / 1272.52 | 1.54 / 2.96 / 5.78 | 855.15 | 3,508 | 0.096 | 3.88 |
| 3 | delay5 | 489.15 / 521.94 / 775.11 | 1.46 / 2.31 / 3.67 | 503.52 | 5,958 | 0.069 | 3.89 |
| 3 | delay12 | 484.87 / 513.17 / 808.26 | 1.54 / 2.30 / 4.96 | 501.92 | 5,977 | 0.068 | 3.88 |
| 3 | sqlite | 467.26 / 1177.76 / 1306.14 | 4.43 / 7.80 / 12.09 | 2,197.07 | 1,365 | 0.109 | 5.06 |
| 16 | control | 562.78 / 647.94 / 1048.05 | 1.41 / 9.59 / 36.81 | 582.75 | 27,456 | 0.210 | 9.08 |
| 16 | now | 572.35 / 672.52 / 1346.11 | 1.43 / 5.80 / 38.13 | 626.36 | 25,545 | 0.217 | 9.05 |
| 16 | delay5 | 562.94 / 638.07 / 1003.24 | 1.37 / 11.48 / 36.22 | 581.23 | 27,528 | 0.210 | 9.08 |
| 16 | delay12 | 559.70 / 626.98 / 806.09 | 1.41 / 14.63 / 37.81 | 575.83 | 27,786 | 0.210 | 9.06 |
| 16 | sqlite | 459.83 / 1123.55 / 1303.72 | 4.32 / 7.41 / 11.30 | 10,064.90 | 1,590 | 0.531 | 10.14 |

| Clients | Mode | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | control | sqlite | 0/7 | 7/7 | 7/7 | +19.00 |
| 3 | now | control | 0/7 | 0/7 | 0/7 | +442.30 |
| 3 | now | sqlite | 0/7 | 4/7 | 7/7 | +466.85 |
| 3 | delay5 | control | 3/7 | 4/7 | 3/7 | +3.11 |
| 3 | delay5 | sqlite | 0/7 | 7/7 | 7/7 | +22.70 |
| 3 | delay12 | control | 5/7 | 3/7 | 3/7 | -3.56 |
| 3 | delay12 | sqlite | 0/7 | 7/7 | 7/7 | +20.70 |
| 16 | control | sqlite | 0/7 | 7/7 | 7/7 | +101.81 |
| 16 | now | control | 2/7 | 2/7 | 1/7 | +9.87 |
| 16 | now | sqlite | 0/7 | 3/7 | 7/7 | +113.02 |
| 16 | delay5 | control | 4/7 | 3/7 | 3/7 | -4.37 |
| 16 | delay5 | sqlite | 0/7 | 6/7 | 7/7 | +102.37 |
| 16 | delay12 | control | 4/7 | 4/7 | 4/7 | -5.85 |
| 16 | delay12 | sqlite | 0/7 | 6/7 | 7/7 | +98.61 |

CPU and peak RSS include setup and exact reopen verification. The
[summary](summary.json) records the binary fingerprints and paired
deltas. The [raw archive](raw-results.tar.gz) includes timings,
source patch, commands and build and test logs.

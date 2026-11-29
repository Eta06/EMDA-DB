# Dispatch the durable log sync early for contended groups

The x86 experiment starts the data-file sync immediately after
appending a group. The independent boundary still advances after
index preparation, and acknowledgement waits for both syncs and
index publication. The early path selects groups with at least
two or eight queued records. The same prototype also ran with
late dispatch, and the reference binary is from the earlier
[AtlasServer matrix](../2026-11-30-kv-atlas-matched/README.md).

Each client wrote and immediately read 1,000 distinct keys on
ext4 virtio storage. The two embedded binaries ran on CPUs
0–1. Four rotated rounds at one client and eight at three
and sixteen clients verified 624,000 exact pairs across 80
reopens. CPU and peak RSS include setup and reopen.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Completion (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | current | 447.5 / 584.5 / 738.9 | 3.3 / 9.3 / 13.3 | 472.31 | 2,117 | 0.073 | 3.64 |
| 1 | late | 460.6 / 605.6 / 774.4 | 3.5 / 9.8 / 14.1 | 481.73 | 2,076 | 0.075 | 3.62 |
| 1 | min2 | 459.3 / 626.1 / 827.9 | 3.4 / 10.3 / 15.9 | 462.10 | 2,164 | 0.074 | 3.74 |
| 1 | min8 | 432.3 / 593.9 / 742.2 | 3.3 / 9.1 / 14.5 | 444.10 | 2,252 | 0.070 | 3.63 |
| 3 | current | 521.9 / 682.4 / 889.8 | 3.2 / 6.8 / 13.5 | 541.98 | 5,535 | 0.145 | 4.41 |
| 3 | late | 512.1 / 639.0 / 810.7 | 3.2 / 6.5 / 11.7 | 528.50 | 5,676 | 0.137 | 4.44 |
| 3 | min2 | 513.7 / 658.6 / 881.0 | 3.1 / 6.5 / 12.5 | 534.22 | 5,616 | 0.136 | 4.41 |
| 3 | min8 | 526.9 / 686.4 / 1049.8 | 3.2 / 6.9 / 13.4 | 541.68 | 5,538 | 0.143 | 4.46 |
| 16 | current | 691.4 / 1387.1 / 1758.4 | 1.6 / 6.5 / 22.2 | 775.82 | 20,623 | 0.380 | 9.49 |
| 16 | late | 682.0 / 1386.3 / 1698.5 | 1.6 / 6.7 / 22.7 | 760.61 | 21,036 | 0.379 | 9.56 |
| 16 | min2 | 700.0 / 1452.7 / 1951.7 | 1.6 / 7.0 / 23.4 | 795.05 | 20,125 | 0.392 | 9.59 |
| 16 | min8 | 700.4 / 1491.4 / 2149.4 | 1.6 / 7.2 / 24.0 | 775.82 | 20,623 | 0.377 | 9.56 |


At 16 clients, both early thresholds raised pooled p50 and p99
relative to the same binary with late dispatch. Each early
threshold finished faster in three of eight paired rounds. At
three clients the two-record threshold won four of eight write
medians. The one-client threshold modes do not dispatch early,
so their spread shows run-to-run variation. These results do
not justify adopting either early threshold.

The candidate passed 19 preallocated-log, atomic batch and
read-set transaction tests. [Summary](summary.json) includes
paired wins and extreme latency percentiles. The
[raw archive](raw-results.tar.gz) includes source generation,
commands, binary hashes and all request samples.

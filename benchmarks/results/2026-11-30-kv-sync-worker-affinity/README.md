# Sync worker affinity within the existing CPU budget

The AtlasServer pilot ran the same embedded EMDA executable in
all cases. The process was restricted to CPUs 0–1. A small libc
wrapper changed the log sync worker's CPU affinity at its first
data sync. The two pinned modes restricted it to CPU 0 or CPU 1.
Caller threads retained the same CPU set, and both files were
still synchronized before acknowledging a write.

The original control omitted the wrapper. The probe control
loaded the wrapper and kept the worker's original affinity.
Four rounds at one client and eight rounds at three and sixteen
clients rotated the four modes. Each client wrote and immediately
read 1,000 distinct keys. All 80 cases verified 624,000 exact
pairs after reopening. CPU and RSS cover setup through verification.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | control | 433.7 / 543.2 / 638.2 | 3.3 / 7.5 / 11.8 | 456.36 | 2,191 | 0.076 | 3.62 |
| 1 | probe-control | 443.1 / 557.5 / 670.7 | 3.4 / 8.0 / 13.0 | 457.83 | 2,184 | 0.075 | 3.65 |
| 1 | cpu0 | 428.4 / 558.6 / 705.6 | 3.3 / 7.4 / 12.2 | 451.97 | 2,213 | 0.074 | 3.74 |
| 1 | cpu1 | 464.7 / 609.3 / 763.5 | 3.7 / 8.3 / 13.7 | 487.72 | 2,050 | 0.104 | 3.78 |
| 3 | control | 495.9 / 658.5 / 831.8 | 3.1 / 6.5 / 12.3 | 513.99 | 5,837 | 0.133 | 4.43 |
| 3 | probe-control | 487.9 / 625.5 / 817.6 | 2.9 / 6.4 / 12.1 | 510.88 | 5,872 | 0.131 | 4.47 |
| 3 | cpu0 | 484.9 / 621.7 / 819.6 | 2.9 / 6.4 / 12.3 | 496.75 | 6,039 | 0.124 | 4.50 |
| 3 | cpu1 | 487.0 / 608.7 / 727.1 | 2.9 / 6.3 / 11.0 | 505.56 | 5,934 | 0.134 | 4.44 |
| 16 | control | 615.0 / 1212.1 / 1437.4 | 1.3 / 5.7 / 19.2 | 690.68 | 23,166 | 0.344 | 9.59 |
| 16 | probe-control | 610.5 / 1231.5 / 1740.4 | 1.4 / 5.8 / 18.7 | 671.77 | 23,818 | 0.323 | 9.59 |
| 16 | cpu0 | 628.6 / 1253.4 / 1560.4 | 1.4 / 6.0 / 20.3 | 698.35 | 22,911 | 0.344 | 9.55 |
| 16 | cpu1 | 619.0 / 1211.4 / 1510.5 | 1.4 / 5.8 / 19.7 | 671.81 | 23,816 | 0.336 | 9.57 |


CPU 0 slightly lowered the pooled three-client write median.
At sixteen clients both CPU assignments raised it relative
to the probe control. The single-client p99 also rose with
either assignment. The result does not support changing normal
worker placement.

[Summary](summary.json) includes paired wins, extra percentiles
and executable fingerprints. The [raw archive](raw-results.tar.gz)
contains all samples and the launcher.

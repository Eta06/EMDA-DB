# Native NVMe flush timing during durable KV writes

Pi 5 ran on NVMe ext4 with benchmark CPUs 0–1. Three rotations
at three and sixteen clients compared EMDA's independent-witness
preallocated Store with embedded SQLite 3.54.1, WAL/FULL and a
15-second busy timeout. The group-reuse and pending-view
experiments were disabled. Each client wrote 1,000 distinct
keys and immediately checked each value. All 24 cases reopened
and verified 228,000 exact key/value pairs.

Private Linux ftrace instances used the same monotonic clock.
One collected only the benchmark process and descendants' fsync
and fdatasync calls. The other selected NVMe flush issues and
completions for the parent block device. No trace events were
lost to buffer overwrite. The benchmark ran under the ordinary
account in every case. Trace instances were removed after capture.
[Linux ftrace documentation](https://docs.kernel.org/trace/ftrace.html)

## Timeline

| Clients | Matched EMDA groups | Groups with two issues and two completions | Both syncs p50 / p95 / p99 (µs) | Completion spacing p50 / p95 / p99 (µs) | Last completion to sync return p50 / p95 / p99 (µs) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 3,004 | 3,004 | 464 / 479 / 495 | 23 / 35 / 38 | 4 / 5 / 8 |
| 16 | 3,013 | 3,013 | 473 / 493 / 501 | 24 / 36 / 38 | 4 / 5 / 8 |

The analysis matched each EMDA log worker fdatasync with the
overlapping leader fdatasync. At sixteen clients the two
syscalls overlapped by a median 441 µs. The second observed
block issue commonly preceded the first completion. The timing
does not justify treating the syncs as two serial 400 µs waits.
Each group window contained two flush issues and two completions.
Those events describe the whole device and carry no shared request
ID. The analysis leaves overlapping flushes individually unpaired.
EMDA groups are measured once per group, while write benchmarks
and SQLite client syscalls are measured per observation.

## Observed timings

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | emda-control | 496.00 / 585.59 / 954.53 | 1.52 / 3.91 / 6.52 | 503.96 | 5,953 | 0.067 | 3.50 |
| 3 | sqlite-control | 465.02 / 1205.59 / 1479.76 | 4.18 / 6.13 / 21.46 | 2,247.81 | 1,335 | 0.099 | 5.06 |
| 3 | emda-trace | 493.74 / 511.26 / 563.03 | 1.56 / 1.89 / 2.59 | 505.96 | 5,929 | 0.075 | 3.50 |
| 3 | sqlite-trace | 507.17 / 1284.40 / 2051.66 | 4.63 / 20.85 / 24.89 | 2,326.98 | 1,289 | 0.165 | 5.06 |
| 16 | emda-control | 583.68 / 1011.37 / 2734.40 | 1.44 / 8.89 / 34.91 | 645.99 | 24,768 | 0.234 | 7.17 |
| 16 | sqlite-control | 471.91 / 1261.87 / 2098.57 | 4.43 / 15.24 / 22.22 | 10,311.70 | 1,552 | 0.589 | 10.14 |
| 16 | emda-trace | 564.28 / 623.29 / 652.50 | 1.39 / 22.07 / 37.72 | 581.47 | 27,516 | 0.207 | 6.78 |
| 16 | sqlite-trace | 471.26 / 1203.87 / 2130.25 | 4.67 / 17.28 / 22.80 | 10,320.42 | 1,550 | 0.713 | 9.62 |

EMDA's sixteen-client sync group median alone was close to the
untraced SQLite write median. Together with the earlier
[request-aligned measurement](../2026-11-30-kv-request-phase-trace/README.md),
this supports testing a lower-cost durability barrier as well
as reducing the work around sync. Trace-on latency varied
against the matched controls, and SQLite's three-client pooled
median increased from 465 to 507 µs. The traces diagnose the
storage path. Untraced matched runs establish competitor wins.
CPU and RSS cover setup and exact verification.

[Summary and trace counts](summary.json) · [Raw traces and scripts](raw-results.tar.gz)

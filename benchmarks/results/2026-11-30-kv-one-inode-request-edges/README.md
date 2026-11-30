# Caller and publication timing for one-inode durable KV

This Pi 5 NVMe ext4 diagnostic used CPUs 0–1 and seven rotations
with sixteen clients. Each client attempted 1,000 distinct durable
writes and verified immediate reads. The same EMDA binary ran the
one-inode protocol with ordinary and combined admission, each
with timing collection off and on. SQLite 3.54.1 was pinned to
the prior build with WAL/FULL and a 15-second busy timeout.
All 35 cases verified 560,000 exact pairs after reopening.

The instrumented builds use one monotonic origin for engine and
benchmark timestamps. The runner joined 224,000 unique request keys
to the exact admission and pre-wake timestamps inside their public
write calls, with all phases accounting for the measured duration.
The collection timer overlaps the queue. Publication-to-return is
measured from before notifications, and includes probe bookkeeping
and any scheduling between notification and caller return.

The first launch reused a stale release artifact from a shared Cargo
target and therefore emitted no timestamps. The harness rejected
that case. The final build marked the changed sources as fresh,
checked that the binary differed, and rotated the complete matrix
from scratch. Both logs are archived.

| Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| inline | 547.78 / 625.83 / 702.00 | 1.35 / 5.07 / 29.72 | 552.62 | 28,953 | 0.176 | 7.59 |
| inline-traced | 542.55 / 611.63 / 667.31 | 1.35 / 4.00 / 26.87 | 557.54 | 28,697 | 0.431 | 9.58 |
| combined | 540.98 / 596.78 / 672.13 | 1.30 / 4.72 / 26.63 | 558.46 | 28,650 | 0.180 | 7.17 |
| combined-traced | 546.02 / 600.90 / 647.83 | 1.30 / 3.72 / 25.50 | 561.35 | 28,503 | 0.433 | 9.17 |
| sqlite | 460.30 / 1120.76 / 1228.57 | 4.30 / 6.78 / 9.63 | 9,933.98 | 1,611 | 0.523 | 10.14 |

| Mode | Requests | Pre-admission p50 / p95 (µs) | Queue p50 / p95 (µs) | Sync p50 / p95 (µs) | Publication-to-return p50 / p95 (µs) |
| --- | --- | ---: | ---: | ---: | ---: |
| inline-traced | all (112,000) | 0.91 / 59.44 | 26.22 / 49.98 | 456.07 / 475.15 | 34.72 / 61.20 |
| inline-traced | at-or-above-p95 (5,603) | 60.24 / 92.44 | 23.63 / 473.70 | 468.37 / 556.67 | 56.54 / 108.02 |
| inline-traced | rank-0-3 (27,772) | 0.87 / 42.89 | 41.02 / 56.44 | 456.05 / 475.06 | 19.57 / 46.76 |
| inline-traced | rank-4-7 (27,772) | 0.83 / 53.11 | 31.22 / 43.61 | 456.05 / 475.06 | 33.11 / 51.85 |
| inline-traced | rank-8-11 (27,772) | 0.96 / 58.22 | 20.85 / 30.87 | 456.05 / 475.06 | 42.26 / 62.26 |
| inline-traced | rank-12-15 (27,772) | 40.52 / 66.57 | 8.87 / 16.83 | 456.05 / 475.06 | 45.65 / 69.13 |
| combined-traced | all (112,000) | 0.83 / 57.52 | 27.24 / 51.37 | 457.70 / 474.09 | 32.98 / 58.37 |
| combined-traced | at-or-above-p95 (5,601) | 54.74 / 87.39 | 24.67 / 472.94 | 469.57 / 552.87 | 49.11 / 87.63 |
| combined-traced | rank-0-3 (27,752) | 0.81 / 45.20 | 42.15 / 56.37 | 457.70 / 474.09 | 19.98 / 49.80 |
| combined-traced | rank-4-7 (27,752) | 0.78 / 52.39 | 32.48 / 44.19 | 457.70 / 474.09 | 31.30 / 45.96 |
| combined-traced | rank-8-11 (27,752) | 0.93 / 57.30 | 21.83 / 30.65 | 457.70 / 474.09 | 40.43 / 57.48 |
| combined-traced | rank-12-15 (27,752) | 39.02 / 60.74 | 9.74 / 16.46 | 457.70 / 474.09 | 45.02 / 63.50 |

For the inline mode in full groups of sixteen, the first four
admitted requests spent a median of 19.57 µs between publication and
return, compared with 45.65 µs for the final four. The final four also
had a 40.52 µs median before admission, versus 0.87 µs for the first
four. Retaining the admission guard left the same rank pattern in
place, with the final four spending 45.02 µs after publication and
39.02 µs before admission. The probe and its output increase recorded
process CPU. Treat the phase split as diagnostic and compare the
competitive results using the probe-off modes.

[Summary and phase distributions](summary.json) · [Raw logs, samples and source recipe](raw-results.tar.gz) ·
[Previous admission trial](../2026-11-30-kv-inline-admission/README.md)

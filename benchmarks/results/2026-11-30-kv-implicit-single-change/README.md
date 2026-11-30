# Remove the single-write pending-key allocation

Single-key requests already have an owned index key and an
encoded record. The prototype drops the third allocation, a
one-element vector holding the key's encoded range. Retirement
can still find the key in the immutable encoded bytes after
publication moves the owned index key. Atomic batches retain
their child-range vector. The pending map, admission quotas,
append order, independent syncs, and publication gate retain
the current engine's implementation.

This isolates one change from the earlier
[encoded pending-key prototype](../2026-11-30-kv-encoded-pending/README.md),
which also changed map keys and index publication. The revised
prototype keeps the existing map and index keys.

Pi 5 used native NVMe ext4 and CPUs 0–1. Packed EMDA and the
prototype used the preallocated Store. Embedded SQLite 3.54.1
used WAL/FULL and a 15-second busy timeout. Each client wrote
1,000 distinct keys with immediate readback. Nine rotated
rounds at three clients and seven at sixteen yielded **48 cases
and 417,000 exact reopened pairs**. CPU and peak RSS include
setup through verification.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA current | 483.17 / 506.04 / 571.94 | 1.56 / 2.41 / 3.81 | 495.76 | 6,051 | 0.067 | 3.53 |
| 3 | implicit single key | 486.98 / 533.68 / 687.02 | 1.44 / 3.11 / 4.67 | 498.10 | 6,023 | 0.065 | 3.56 |
| 3 | SQLite | 480.81 / 1191.18 / 1487.20 | 4.63 / 9.39 / 15.19 | 2,230.05 | 1,345 | 0.117 | 5.11 |
| 16 | EMDA current | 562.67 / 650.83 / 1047.15 | 1.37 / 8.26 / 35.76 | 576.34 | 27,761 | 0.194 | 7.09 |
| 16 | implicit single key | 565.98 / 655.76 / 1238.76 | 1.39 / 4.59 / 33.24 | 593.72 | 26,949 | 0.198 | 7.09 |
| 16 | SQLite | 456.96 / 1125.78 / 1301.68 | 4.33 / 8.46 / 13.43 | 10,130.67 | 1,579 | 0.548 | 9.59 |

| Clients | Mode | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | EMDA current | SQLite | 3/9 | 9/9 | 9/9 | +7.54 |
| 3 | implicit single key | EMDA current | 3/9 | 4/9 | 3/9 | +2.07 |
| 3 | implicit single key | SQLite | 4/9 | 9/9 | 9/9 | +1.80 |
| 16 | EMDA current | SQLite | 0/7 | 7/7 | 7/7 | +99.26 |
| 16 | implicit single key | EMDA current | 4/7 | 3/7 | 3/7 | -0.56 |
| 16 | implicit single key | SQLite | 0/7 | 5/7 | 7/7 | +101.04 |

The prototype raised the paired three-client write median
by 2.07 µs. At sixteen it reduced the paired median by
0.56 µs and won 4/7 rounds, while pooled write p99 rose
from 1,047 to 1,239 µs and median throughput fell.
SQLite led all seven sixteen-client write medians by a
paired median of 101.04 µs. EMDA finished ahead of SQLite
in every paired workload. This result does not support
adopting the allocation change by itself.

Warnings-denied all-target Clippy and 52 storage and
transaction tests passed on Pi. An additional eight
pipelined commit tests passed on Atlas, including overlapping
pending point and range validation. In four separate Atlas
fault cases, holding either actual file sync withheld success.
Injecting EIO into either sync returned an uncertain result.
All four cases verified 260 exact reopened pairs in total.
Fault results are separate from the timing matrix.

[Summary and paired results](summary.json) ·
[Raw measurements, source patch and replay](raw-results.tar.gz)

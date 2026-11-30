# Independent sync start offsets on Pi 5

This screen tested whether changing the start order and spacing of
two file syncs could reduce durable write latency or completed NVMe
flushes without changing the two-file durability barrier. A probe
wrote groups of synthetic 112-byte log records and a 36-byte marker
to separate initialized inodes, then waited for both `fdatasync`
calls before starting the next group. Fixture setup also synchronized
the directory. The caller and log worker were pinned to CPUs 0 and 1,
respectively, on native Pi 5 NVMe ext4.

The natural control starts both calls after dispatch without a
time gate. The other modes schedule an earliest start 12 µs in the
future, then shift one call relative to the other. A negative offset
starts the log first. A positive offset starts the boundary first.
The observed skew uses userspace timestamps immediately before
each call. Group latency includes writes, gating, both syncs,
and the worker handoff.

Eight rotated rounds ran each condition at three and sixteen
records per group. All **128 cases verified 729,600 log records and
128 final boundaries** byte-for-byte after closing and reopening
both files. Group percentiles pool request samples. The paired p50
difference compares each round against the natural control. CPU and
peak RSS cover setup through verification. The flush counter covers
the whole device including fixture setup and can include unrelated
activity. [Linux I/O statistics](https://docs.kernel.org/admin-guide/iostats.html)

| Records/group | Target offset (µs) | Observed skew (µs) | Group p50 / p95 / p99 (µs) | Window (ms) | Groups/s | CPU (ms) | Peak RSS (MiB) | Flushes median (min–max) | Paired p50 delta (µs) | p50 wins |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | natural | +2.59 | 468.04 / 487.96 / 506.20 | 281.17 | 2,134 | 19.73 | 16.11 | 1202 (1202–1203) | — | — |
| 3 | 0 | +0.00 | 477.48 / 495.50 / 506.02 | 287.37 | 2,088 | 29.42 | 16.11 | 1202 (1202–1202) | +10.76 | 3/8 |
| 3 | -8 | -8.00 | 476.54 / 493.57 / 504.57 | 289.20 | 2,075 | 34.29 | 16.11 | 1202 (1202–1202) | +6.72 | 1/8 |
| 3 | 8 | +8.00 | 480.48 / 498.52 / 524.28 | 294.48 | 2,038 | 39.92 | 15.86 | 1202 (1202–1202) | +11.08 | 1/8 |
| 3 | -25 | -25.00 | 488.50 / 859.30 / 873.24 | 384.04 | 1,562 | 47.80 | 15.86 | 1202 (1202–1202) | +194.77 | 1/8 |
| 3 | 25 | +25.00 | 489.39 / 855.68 / 903.20 | 312.22 | 1,922 | 54.66 | 15.86 | 1202 (1202–1212) | +25.51 | 0/8 |
| 3 | -80 | -80.00 | 845.33 / 887.19 / 943.13 | 511.90 | 1,172 | 81.14 | 15.86 | 1202 (1202–1206) | +379.63 | 0/8 |
| 3 | 80 | +80.00 | 860.70 / 894.04 / 930.22 | 526.50 | 1,140 | 80.50 | 15.86 | 1202 (1202–1202) | +396.17 | 0/8 |
| 16 | natural | +2.61 | 469.63 / 491.54 / 523.93 | 287.35 | 2,088 | 29.45 | 19.11 | 1202 (1202–1204) | — | — |
| 16 | 0 | +0.00 | 477.93 / 499.94 / 509.00 | 291.79 | 2,056 | 33.69 | 19.11 | 1202 (1202–1202) | +8.00 | 2/8 |
| 16 | -8 | -8.00 | 479.09 / 503.17 / 530.63 | 291.78 | 2,056 | 42.48 | 19.11 | 1202 (1202–1202) | +9.58 | 1/8 |
| 16 | 8 | +8.00 | 485.65 / 505.00 / 524.20 | 296.03 | 2,027 | 42.34 | 18.86 | 1202 (1202–1202) | +14.82 | 0/8 |
| 16 | -25 | -25.00 | 495.83 / 875.43 / 889.17 | 397.79 | 1,508 | 48.82 | 18.86 | 1202 (1202–1202) | +24.43 | 0/8 |
| 16 | 25 | +25.00 | 494.33 / 874.22 / 901.76 | 348.27 | 1,723 | 51.10 | 18.86 | 1202 (1202–1202) | +25.37 | 1/8 |
| 16 | -80 | -80.00 | 863.44 / 898.45 / 912.41 | 522.75 | 1,148 | 81.73 | 18.86 | 1202 (1202–1202) | +393.92 | 0/8 |
| 16 | 80 | +80.00 | 863.57 / 898.18 / 955.78 | 527.58 | 1,137 | 85.40 | 18.86 | 1202 (1202–1202) | +389.55 | 0/8 |

Every condition had a median of 1,202 completed flushes per 600
groups, including setup. All gated variants had a slower paired
median at both group sizes. At sixteen records, simultaneous
userspace starts added 8.00 µs to the paired median, while
shifting a start by 80 µs in either direction added about
390 µs. The gates include additional waiting and CPU work.
The absolute latency changes therefore describe these
implementations of the offsets, including their overhead.

The measurements extend the
[shared-start experiment](../2026-11-30-kv-sync-rendezvous/README.md).
They provide no evidence that a deliberate start offset can
reduce the physical flush count or close either open median
in the [matched engine workload](../2026-11-30-kv-current-refresh-mixed/README.md).
This was a clean-reopen file-level screen.

[Verified summary](summary.json) · [Raw measurements and replay](raw-results.tar.gz)

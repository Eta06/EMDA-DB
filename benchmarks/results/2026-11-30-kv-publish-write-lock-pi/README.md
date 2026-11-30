# Index write-lock acquisition for durable KV on Pi 5

This experiment isolates the index lock change from the earlier
[RyzenServer publication experiment](../2026-11-30-kv-index-publication-lock/README.md).
The prior experiment also changed batch-update allocation.
This candidate changes only publication after the durability
barrier. It takes the index write lock immediately, publishes
under that lock if it owns the only index reference, and releases
the lock to clone when the root is shared. After cloning it
rechecks the root and generation before publishing. Both
EMDA binaries retain the same record format, two independent
file syncs, and acknowledgment sequence.

The control digest matches the binary from the
[sparse batch-update experiment](../2026-11-30-kv-sparse-batch-updates/README.md).
The candidate starts from the same source revision.
SQLite 3.54.1 uses WAL/FULL and a 15-second busy timeout.
The three binaries ran seven rotated rounds at one, three,
and sixteen clients, on CPUs 0–1 on Pi 5 NVMe ext4. Each client
wrote 1,000 distinct values and checked each one immediately.
All 63 cases verified 420,000 exact pairs after reopening.
CPU and peak RSS include setup through verification.

Warnings-denied Clippy and 43 Rust tests passed. These include
concurrent snapshot capture during cloning, failed publication
after a generation change, panic and sync failure handling,
atomic batches, read-set transactions, and recovery. All
SQLite cases completed within the configured lock timeout.

## Results

| Clients | Engine | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 480.02 / 501.83 / 520.94 | 1.43 / 2.19 / 3.20 | 489.57 | 2,043 | 0.045 | 2.98 |
| 1 | EMDA write lock | 482.48 / 506.61 / 516.91 | 1.48 / 2.20 / 2.65 | 490.94 | 2,037 | 0.038 | 3.00 |
| 1 | SQLite | 1087.22 / 1195.29 / 1526.83 | 4.93 / 7.74 / 12.43 | 977.66 | 1,023 | 0.040 | 4.39 |
| 3 | EMDA write lock | 495.13 / 538.41 / 938.11 | 1.67 / 3.00 / 6.82 | 508.86 | 5,895 | 0.093 | 3.52 |
| 3 | SQLite | 468.76 / 1151.14 / 1414.11 | 4.35 / 7.11 / 11.02 | 2,194.94 | 1,367 | 0.099 | 5.08 |
| 3 | EMDA control | 491.33 / 518.02 / 578.96 | 1.50 / 2.37 / 3.26 | 502.15 | 5,974 | 0.065 | 3.50 |
| 16 | SQLite | 460.46 / 1113.52 / 1220.66 | 4.37 / 7.11 / 10.39 | 10,007.09 | 1,599 | 0.502 | 10.08 |
| 16 | EMDA control | 562.07 / 643.09 / 906.66 | 1.45 / 13.81 / 36.98 | 572.52 | 27,947 | 0.191 | 7.66 |
| 16 | EMDA write lock | 566.37 / 642.44 / 760.09 | 1.43 / 11.78 / 36.91 | 575.07 | 27,823 | 0.190 | 7.59 |

| Clients | Opponent | p50 wins | p99 wins | Completion wins | Paired p50 delta (µs) | Paired p99 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 3/7 | 5/7 | 3/7 | +6.39 | -12.09 | +1.87 |
| 1 | SQLite | 7/7 | 7/7 | 7/7 | -604.42 | -736.26 | -493.00 |
| 3 | EMDA control | 3/7 | 3/7 | 3/7 | +3.41 | +36.18 | +7.05 |
| 3 | SQLite | 0/7 | 6/7 | 7/7 | +32.29 | -701.74 | -1,686.08 |
| 16 | EMDA control | 2/7 | 4/7 | 2/7 | +6.17 | -60.85 | +4.26 |
| 16 | SQLite | 0/7 | 6/7 | 7/7 | +100.32 | -486.72 | -9,405.83 |

The write-lock candidate raised paired write medians versus the
EMDA control at all three concurrencies. At sixteen clients it
lowered paired write p99 by 60.85 µs and raised paired write p50
by 6.17 µs. It lowered pooled read p95 from 13.81 to 11.78 µs.
At three clients, median CPU rose from 0.065 to 0.093 seconds.
The candidate completed every paired SQLite workload earlier.
SQLite retained all seven three- and sixteen-client write medians.

The one-lock path stays experimental. This test exercises the
isolated lock change on Pi. The combined Ryzen result did not
isolate its lock and allocation changes.

[Verified summary](summary.json) · [Raw samples, patch, and replay](raw-results.tar.gz)

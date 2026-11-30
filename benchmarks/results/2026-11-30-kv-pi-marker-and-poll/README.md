# Independent KV sync scheduling and marker writes on Pi 5

These two file-level screens follow the
[request phase trace](../2026-11-30-kv-packed-phase-trace/README.md).
Both use the native Pi 5 NVMe ext4 fixture with CPUs 0–1, append
groups of three or sixteen synthetic 112-byte records to one inode,
and update a separate commit-boundary inode. Each group waits for
both durable operations to succeed. The repeated writes use
initialized file extents and verify every record and final marker
after close and reopen. The timed groups omit engine admission,
index updates and waiter publication. The experiment measures a clean
reopen and covers no power interruption.

## Commit-boundary write shape

Eight rotated rounds of all eight modes at each group size issued
600 writes per case. All 128 cases verified 729,600 exact records
and 128 final marker pages. The log stays buffered and uses its own
`fdatasync` thread. Only the marker file varies.

`small` and `small-dsync` write the 36-byte marker. Sector modes
write 512 bytes. Other modes write a full 4 KiB page. The suffix
`-dsync` uses `O_DSYNC` for the marker's positioned write
after starting the log worker. The other modes write both files
then run two parallel `fdatasync` calls. Direct modes open only the
marker with `O_DIRECT`.

The 36-byte synchronized write reduced the paired median by 2.53 µs
at sixteen records, with four wins in eight rounds. Its pooled p99
fell from 535.07 to 494.87 µs. At three records its paired median
rose by 0.49 µs. The buffered sector mode led six of eight paired
medians at three records with a 3.18 µs gain. Its sixteen-record
paired median rose by 0.57 µs. The direct synchronized modes
roughly doubled elapsed time even though the block device reported
about one flush per group.

| Records/group | Marker mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | RSS (MiB) | Device flushes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | `small` | 465.35 / 487.26 / 529.15 | 282.34 | 6,375 | 19.46 | 0.53 | 1,202 |
| 3 | `small-dsync` | 465.93 / 484.48 / 501.69 | 282.21 | 6,378 | 19.29 | 0.53 | 1,202 |
| 3 | `buffered-page` | 463.19 / 482.96 / 500.59 | 282.87 | 6,363 | 19.87 | 0.53 | 1,202 |
| 3 | `direct-page` | 843.06 / 875.94 / 909.37 | 510.09 | 3,529 | 19.28 | 0.53 | 1,202 |
| 3 | `buffered-dsync` | 463.96 / 483.81 / 520.37 | 280.46 | 6,418 | 19.86 | 0.53 | 1,202 |
| 3 | `direct-dsync` | 924.96 / 1011.11 / 1032.02 | 564.94 | 3,186 | 17.66 | 0.53 | 602 |
| 3 | `sector-buffered-dsync` | 461.09 / 480.33 / 489.39 | 279.06 | 6,450 | 19.39 | 0.53 | 1,202 |
| 3 | `sector-direct-dsync` | 918.54 / 1002.91 / 1016.54 | 561.88 | 3,204 | 16.87 | 0.53 | 602 |
| 16 | `small` | 466.69 / 497.46 / 535.07 | 282.26 | 34,012 | 23.26 | 0.53 | 1,202 |
| 16 | `small-dsync` | 466.67 / 485.70 / 494.87 | 282.49 | 33,983 | 23.09 | 0.53 | 1,202 |
| 16 | `buffered-page` | 469.81 / 489.26 / 511.39 | 284.10 | 33,791 | 23.66 | 0.53 | 1,202 |
| 16 | `direct-page` | 848.74 / 895.48 / 963.07 | 512.96 | 18,715 | 23.17 | 0.53 | 1,202 |
| 16 | `buffered-dsync` | 468.35 / 486.94 / 494.70 | 282.95 | 33,928 | 23.41 | 0.53 | 1,202 |
| 16 | `direct-dsync` | 922.91 / 1014.56 / 1042.00 | 570.43 | 16,830 | 25.39 | 0.53 | 602 |
| 16 | `sector-buffered-dsync` | 469.41 / 487.19 / 505.93 | 286.10 | 33,555 | 23.24 | 0.53 | 1,202 |
| 16 | `sector-direct-dsync` | 930.76 / 1010.05 / 1024.30 | 563.52 | 17,036 | 20.35 | 0.53 | 602 |

## Submit the two file syncs through io_uring

Ten rotated rounds of five modes at each group size issued 700 groups
per case. All 100 cases verified 665,000 exact records and 100 final
markers. All modes use buffered positioned writes to both files first.
The control uses the caller and one dedicated thread for the two
`fdatasync` calls. Ring modes submit two `IORING_OP_FSYNC` requests
with `IORING_FSYNC_DATASYNC` and check both completion results.
The `async` suffix sets `IOSQE_ASYNC`. The `poll` suffix uses
`SQPOLL` pinned to CPU 1 with a 2 ms idle timeout.
[Linux SQPOLL manual](https://man7.org/linux/man-pages/man7/io_uring_sqpoll.7.html)

Every ring mode lost every paired median and completion window at
both group sizes. At sixteen records the best ring pooled median
was 858.30 µs versus the two-thread control at 468.22 µs. All modes
had the same median count of 1,402 device flushes. On CPUs 0–1,
busy CPU time per run rose from 0.030 s in the control to 0.635 s in
the ring polling mode. The measurement counts activity on those
CPUs even when it occurs outside the benchmark process.

| Records/group | Sync mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | Process CPU (ms) | RSS (MiB) | Busy CPU 0–1 (s) | Paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | `parallel` | 462.78 / 481.39 / 494.63 | 326.94 | 6,423 | 22.33 | 0.53 | 0.025 | — |
| 3 | `ring` | 861.67 / 889.61 / 908.09 | 607.81 | 3,455 | 26.91 | 0.53 | 0.020 | +398.81 |
| 3 | `ring-async` | 857.98 / 894.83 / 928.76 | 600.72 | 3,496 | 27.12 | 0.53 | 0.025 | +394.57 |
| 3 | `ring-poll` | 849.43 / 884.26 / 950.35 | 601.07 | 3,494 | 620.52 | 0.53 | 0.625 | +384.51 |
| 3 | `ring-poll-async` | 856.04 / 884.15 / 936.37 | 601.47 | 3,491 | 621.66 | 0.53 | 0.625 | +394.59 |
| 16 | `parallel` | 468.22 / 490.98 / 502.28 | 328.05 | 34,142 | 26.88 | 0.53 | 0.030 | — |
| 16 | `ring` | 865.57 / 897.46 / 912.72 | 604.59 | 18,525 | 31.29 | 0.53 | 0.040 | +399.28 |
| 16 | `ring-async` | 868.37 / 899.20 / 933.05 | 609.84 | 18,365 | 33.33 | 0.53 | 0.035 | +401.22 |
| 16 | `ring-poll` | 858.30 / 896.04 / 905.91 | 599.30 | 18,688 | 627.47 | 0.53 | 0.635 | +388.76 |
| 16 | `ring-poll-async` | 858.70 / 899.59 / 962.50 | 608.37 | 18,410 | 636.94 | 0.53 | 0.640 | +393.48 |

## Benchmark scope

Percentiles pool the successful samples. Paired deltas use the median
difference across rounds. Process CPU and peak RSS cover setup
through exact verification. Device flush counts include setup and
can include other activity on the device. The ring and file
probes use a scratch directory and the ordinary Pi account.

Both screens favor keeping the current parallel buffered path for
median latency. The buffered synchronized marker's tail benefit is
a file-level observation. The three- and sixteen-client end-to-end
SQLite median targets remain open in the
[matched durable KV workload](../2026-11-30-kv-current-refresh-mixed/README.md).

[Marker summary](marker-summary.json) · [Ring summary](ring-summary.json) ·
[Raw measured samples, probes, runners and verification scripts](raw-results.tar.gz)

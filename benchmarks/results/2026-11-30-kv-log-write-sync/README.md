# Combine the log write and log sync on Pi NVMe

This native Pi 5 ext4 diagnostic uses two independently
initialized inodes. Parallel writes both files before starting
the worker's log fdatasync and the caller's boundary fdatasync.
Worker-write moves the positioned log write to that worker.
Log-dsync replaces the worker's positioned log write and
fdatasync with pwritev2 using RWF_DSYNC. The caller still
updates and fdatasyncs the separate boundary. Every iteration
waits for both paths and checks success.

Nine rotated rounds at three and sixteen records per group
ran 1,000 groups per case on CPUs 0–1. All **54 cases verified
513,000 records and 54 final boundaries** byte-for-byte after
reopen. CPU and RSS cover setup and verification. The whole-device
flush counter includes setup and can include other activity.

| Records/group | Mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | RSS (KiB) | Flushes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | parallel | 465.04 / 513.56 / 568.63 | 471.49 | 6,363 | 32.70 | 544 | 2,002 |
| 3 | worker-write | 461.80 / 485.22 / 561.95 | 466.81 | 6,427 | 32.94 | 544 | 2,002 |
| 3 | log-dsync | 469.43 / 525.76 / 675.59 | 485.15 | 6,184 | 42.72 | 544 | 2,002 |
| 16 | parallel | 468.93 / 519.67 / 624.13 | 479.19 | 33,389 | 38.72 | 544 | 2,002 |
| 16 | worker-write | 468.61 / 545.20 / 711.72 | 478.25 | 33,455 | 39.02 | 544 | 2,002 |
| 16 | log-dsync | 464.67 / 488.28 / 551.37 | 472.91 | 33,833 | 38.78 | 544 | 2,002 |

| Records/group | Mode | Against | Paired p50 change (µs) | p50 wins | p99 wins | Completion wins |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | worker-write | parallel | −0.96 | 5/9 | 5/9 | 4/9 |
| 3 | log-dsync | parallel | +2.54 | 3/9 | 3/9 | 3/9 |
| 3 | log-dsync | worker-write | +9.09 | 2/9 | 3/9 | 4/9 |
| 16 | worker-write | parallel | +2.07 | 4/9 | 5/9 | 4/9 |
| 16 | log-dsync | parallel | −2.00 | 7/9 | 7/9 | 7/9 |
| 16 | log-dsync | worker-write | −3.52 | 6/9 | 6/9 | 5/9 |

Fusing the log calls helped the sixteen-record tail, with a
2 µs paired median improvement against parallel. The three-record
median and p99 increased, and median device flushes were unchanged.
Worker-write and log-dsync permit the boundary to synchronize
before the log write completes. Clean reopen here does not qualify
that ordering for engine crash recovery, error outcomes or a power
interruption. The current engine dispatch remains in use.

[Verified measurements](summary.json) ·
[Exact samples, probe, build log and analyzer](raw-results.tar.gz).

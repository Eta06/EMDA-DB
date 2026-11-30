# Foreground and background ownership of durable KV file syncs

The preallocated Store synchronizes its log and independent boundary
before publication and acknowledgement. The reference build sends
the log sync to the background worker. The experimental executable
runs the same ownership assignment in log-worker mode and sends
the boundary to the worker in marker-worker mode. In both modes the
foreground operation and the worker result must complete. A log error
takes precedence when both operations report errors.

The embedded suite on Pi 5 NVMe ext4 used CPUs 0–1. Mixed clients
wrote and immediately read 1,000 distinct keys each. The batch suite
used 16 clients and groups of 1,000 through 1,024,000 keys. The 72
timed cases verified 9,636,000 exact reopened pairs. Process CPU and
peak RSS include setup through verification. Warnings-denied Clippy
and 41 storage and transaction tests per mode passed.

Marker-worker raised the same-binary sixteen-client pooled write
median from 0.548 to 0.552 ms and pooled p99 from 0.653 to 0.953 ms.
At three clients it kept the same rounded median and lowered pooled
p99 from 0.640 to 0.527 ms, with four of seven paired wins on p99.
It lengthened completion in all three large-batch rounds relative
to the same binary's log-worker mode. The data do not support
changing sync ownership.

## Acknowledgement and error checks

An untimed fixture held each file's actual sync at entry in both
modes. The other sync returned while the target waited. The driver
observed no acknowledgement until it released the target and that
sync returned successfully. In separate cases it injected `EIO`
for each file and checked that the caller reported an unknown
outcome and refused later reads and writes on that Store instance.
All eight cases reopened and verified 520 exact pairs on the same
boot. This fixture covers file errors and acknowledgement timing.
Physical power-loss behavior requires separate evidence.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | control | 0.472 / 0.499 / 0.602 | 1.39 / 2.46 / 5.52 | 481.02 | 2,079 | 0.038 | 2.97 |
| mixed | 1 | log-worker | 0.474 / 0.496 / 0.582 | 1.39 / 2.50 / 6.28 | 487.54 | 2,051 | 0.038 | 2.97 |
| mixed | 1 | marker-worker | 0.475 / 0.494 / 0.803 | 1.37 / 2.00 / 14.19 | 482.61 | 2,072 | 0.039 | 2.98 |
| mixed | 3 | control | 0.484 / 0.505 / 0.541 | 1.46 / 1.81 / 3.02 | 489.84 | 6,124 | 0.065 | 3.50 |
| mixed | 3 | log-worker | 0.485 / 0.523 / 0.640 | 1.48 / 2.33 / 5.33 | 494.30 | 6,069 | 0.066 | 3.50 |
| mixed | 3 | marker-worker | 0.485 / 0.505 / 0.527 | 1.37 / 1.74 / 2.43 | 497.38 | 6,032 | 0.065 | 3.50 |
| mixed | 16 | control | 0.551 / 0.639 / 1.066 | 1.33 / 16.63 / 33.24 | 564.59 | 28,339 | 0.191 | 6.73 |
| mixed | 16 | log-worker | 0.548 / 0.602 / 0.653 | 1.37 / 17.35 / 34.24 | 560.43 | 28,549 | 0.192 | 7.11 |
| mixed | 16 | marker-worker | 0.552 / 0.623 / 0.953 | 1.33 / 13.35 / 33.28 | 567.78 | 28,180 | 0.191 | 6.81 |
| batch-1m | 16 | control | 24.672 / 29.394 / 32.162 | — | 1,576.99 | 649,338 | 2.831 | 107.98 |
| batch-1m | 16 | log-worker | 24.346 / 27.668 / 29.321 | — | 1,544.44 | 663,023 | 2.764 | 120.25 |
| batch-1m | 16 | marker-worker | 24.949 / 29.081 / 31.109 | — | 1,557.30 | 657,549 | 2.802 | 111.09 |

| Workload | Clients | Build | Control | Write p50 wins | Write p99 wins | Wall wins | Peak RSS wins |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | log-worker | control | 3/7 | 2/7 | 3/7 | 2/7 |
| mixed | 1 | marker-worker | control | 2/7 | 3/7 | 3/7 | 1/7 |
| mixed | 1 | marker-worker | log-worker | 3/7 | 4/7 | 4/7 | 2/7 |
| mixed | 3 | log-worker | control | 3/7 | 4/7 | 3/7 | 2/7 |
| mixed | 3 | marker-worker | control | 3/7 | 3/7 | 3/7 | 2/7 |
| mixed | 3 | marker-worker | log-worker | 3/7 | 4/7 | 4/7 | 3/7 |
| mixed | 16 | log-worker | control | 4/7 | 5/7 | 4/7 | 1/7 |
| mixed | 16 | marker-worker | control | 3/7 | 4/7 | 3/7 | 2/7 |
| mixed | 16 | marker-worker | log-worker | 2/7 | 3/7 | 2/7 | 3/7 |
| batch-1m | 16 | log-worker | control | 3/3 | 2/3 | 3/3 | 0/3 |
| batch-1m | 16 | marker-worker | control | 2/3 | 1/3 | 2/3 | 0/3 |
| batch-1m | 16 | marker-worker | log-worker | 1/3 | 0/3 | 1/3 | 2/3 |

The [summary](summary.json) records paired latency, throughput,
resource use and reopen counts. The [raw archive](raw-results.tar.gz)
contains the timings, build inputs and exact events from the gate
and error checks.

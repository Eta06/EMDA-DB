# Queue the two durable KV file syncs separately on Pi 5

The [previous native io_uring screen](../2026-11-30-kv-pi-marker-and-poll/README.md)
submitted both sync requests to the same ring. This file-level
follow-up compared that arrangement with one ring per file and a
hybrid that uses a ring for the log and caller `fdatasync` for the
commit boundary. The two-thread control uses independent
`fdatasync` calls. Every variant writes both initialized inodes
before requesting sync and waits for two successful durable results.
The split and hybrid ring submissions each set `IOSQE_ASYNC`.
The test measures group I/O without Store admission or index
publication.

Eight rotated rounds of each mode ran on native Pi 5 NVMe ext4,
with CPUs 0–1. Each case wrote 700 groups of three or sixteen
synthetic 112-byte records and updated a separate 36-byte marker.
All 64 cases verified **425,600 exact records and 64 final markers**
after close and reopen. Process CPU and RSS cover setup through
verification. Device flush counts cover all activity on the device.

At sixteen records, both ring-only arrangements lost every paired
median and completion window. The hybrid brought pooled p50 down
to 474.33 µs, against 469.65 µs for the two-thread control. Its
paired median rose by 5.59 µs and it won one of eight paired p50s.
All four modes saw a median of 1,402 device flushes per case. The
probe measures completion timing and flush counts. It cannot
identify the kernel scheduling mechanism behind those timings.

| Records/group | Sync mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | Peak RSS (MiB) | Paired p50 delta (µs) | p50 wins |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | `parallel` | 461.59 / 514.04 / 680.17 | 330.92 | 6,346 | 22.65 | 0.53 | — | — |
| 3 | `ring` | 856.00 / 908.18 / 1032.93 | 602.51 | 3,485 | 27.16 | 0.53 | +393.76 | 0/8 |
| 3 | `split-ring` | 868.55 / 958.15 / 1067.46 | 610.02 | 3,442 | 27.52 | 0.53 | +405.54 | 0/8 |
| 3 | `ring-log-only` | 461.85 / 553.57 / 582.87 | 328.27 | 6,397 | 21.85 | 0.53 | +2.78 | 3/8 |
| 16 | `parallel` | 469.65 / 507.80 / 540.26 | 332.98 | 33,636 | 32.84 | 0.53 | — | — |
| 16 | `ring` | 867.96 / 916.32 / 999.59 | 607.67 | 18,431 | 34.72 | 0.53 | +404.51 | 0/8 |
| 16 | `split-ring` | 873.54 / 1032.91 / 1107.26 | 617.41 | 18,140 | 37.34 | 0.53 | +405.48 | 0/8 |
| 16 | `ring-log-only` | 474.33 / 567.80 / 766.87 | 336.75 | 33,259 | 32.60 | 0.53 | +5.59 | 1/8 |

The tree keeps the parallel buffered file sync path. The original
three- and sixteen-client targets use the
[matched embedded write benchmark](../2026-11-30-kv-current-refresh-mixed/README.md).

[Verified summary](summary.json) ·
[Raw samples, probe, runner and analyzer](raw-results.tar.gz)

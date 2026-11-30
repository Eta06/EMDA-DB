# Engine-level filesystem sync with two independent KV files on Pi 5

This follow-up to the [Lima file diagnostic](../2026-11-30-kv-isolated-syncfs/README.md)
runs actual preallocated Store writes. The probe keeps the log
and commit boundary on separate inodes. Both writes complete
before the original mode awaits their file-specific syncs, or
the probe mode calls syncfs. Index updates and acknowledgements
follow the successful barrier.

Both EMDA modes share the same binary. All cases use a disposable
512 MiB direct-I/O loop device backed by the Pi 5 NVMe volume.
The nested ext4 mount uses data=ordered in a private mount
namespace. SQLite 3.54.1 used WAL/FULL with a 15-second busy wait
on that same mount. The results compare policies inside the
loop fixture. Native filesystem latency can differ.
[Linux syncfs documentation](https://man7.org/linux/man-pages/man2/syncfs.2.html)

Both client counts ran five rotations on CPUs 0–1. Each client
wrote and immediately checked 1,000 distinct values. All 30
cases verified 285,000 exact key/value pairs after clean reopen.
All-target Clippy passed. CPU and RSS include setup through
verification. The scratch image was detached and removed.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | parallel | 519.91 / 1161.83 / 1224.14 | 1.46 / 1.93 / 3.04 | 628.34 | 4,775 | 0.063 | 3.50 |
| 3 | syncfs | 1028.05 / 2382.27 / 4716.58 | 1.63 / 4.67 / 10.72 | 1,278.03 | 2,347 | 0.075 | 3.52 |
| 3 | sqlite | 521.18 / 2161.12 / 2747.32 | 4.67 / 18.91 / 24.17 | 2,816.13 | 1,065 | 0.127 | 5.06 |
| 16 | parallel | 590.44 / 1264.70 / 1855.09 | 1.35 / 17.85 / 35.00 | 710.56 | 22,517 | 0.192 | 7.17 |
| 16 | syncfs | 1100.09 / 1851.03 / 3059.99 | 1.46 / 3.70 / 24.04 | 1,247.70 | 12,824 | 0.191 | 6.75 |
| 16 | sqlite | 480.59 / 1652.40 / 2137.36 | 4.74 / 16.87 / 23.46 | 12,385.96 | 1,292 | 0.593 | 9.62 |

| Clients | Syncfs against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | parallel | 0/5 | 0/5 | 0/5 | +476.52 |
| 3 | sqlite | 0/5 | 2/5 | 5/5 | +515.03 |
| 16 | parallel | 0/5 | 1/5 | 0/5 | +476.42 |
| 16 | sqlite | 0/5 | 3/5 | 5/5 | +578.24 |

At sixteen clients, pooled write p50 rose from 590 to 1,100 µs.
The filesystem barrier lost all five paired medians and
completion windows against parallel file sync at both
concurrencies. Its sixteen-client read p95 improved from
17.85 to 3.70 µs while mixed throughput fell from 22,517 to
12,824 keys/s. This measurement leaves the original sync path
in place. It verifies clean reopen for the probe and does not
establish its behavior under a crash or power interruption.

[Summary and paired deltas](summary.json) · [Raw samples and source](raw-results.tar.gz)

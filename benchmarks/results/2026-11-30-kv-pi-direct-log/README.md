# Direct I/O on the durable KV data log alone

The [earlier Pi probe](../2026-11-30-kv-pi-marker-and-poll/README.md)
varied I/O on the commit-boundary file. This follow-up keeps the
36-byte boundary buffered with its own `fdatasync` and changes
only the synthetic log write and sync. Both files use initialized
extents. Each group waits for successful durability calls on
both independent inodes.

The packed control writes contiguous 112-byte records. The
aligned control writes the same records padded to 512-byte
boundaries, giving 512 bytes per three-record group and 2,048
bytes per sixteen-record group. The direct mode requests
`O_DIRECT` for the aligned log only. These three modes write
the log before dispatching both syncs. The two `dsync` modes move
the log write to its worker and use `O_DSYNC`, with direct or
buffered I/O. Those modes can start the marker sync before the
log write returns. This fixture measures the file operations
and verifies a clean reopen. The Store would need its own
format and crash verification for any such path.

Ten rotated rounds at both group sizes wrote 700 groups per
case on Pi 5 NVMe ext4 with CPUs 0–1. All 100 cases verified
**665,000 exact records**, the zero padding, and 100 final
boundaries after reopen.

Against the aligned buffered control, direct plus separate
sync added **28.78 µs** to the paired p50 at three records and
**43.56 µs** at sixteen. It won zero of ten sixteen-record
p50s. The direct synchronous write added **481.48 µs** at
sixteen records versus the buffered synchronous write.
The buffered synchronous write cut pooled p99 at three
records from 575.04 to 479.76 µs versus packed, while its
paired p50 rose 2.83 µs. The engine keeps buffered log writes.

## Latency and resources

Percentiles pool group samples. Completion, throughput, CPU
and RSS use per-run medians. Process CPU and RSS include
setup through reopen verification. Device flush counts may
include concurrent host activity.

| Records/group | Mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | Peak RSS (MiB) | Device flushes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | `packed` | 458.76 / 534.32 / 575.04 | 324.18 | 6,478 | 22.26 | 0.53 | 1,402 |
| 3 | `aligned` | 462.02 / 533.54 / 582.41 | 326.38 | 6,434 | 22.58 | 0.53 | 1,402 |
| 3 | `direct` | 498.69 / 536.11 / 554.09 | 359.16 | 5,847 | 19.82 | 0.53 | 1,402 |
| 3 | `aligned-dsync` | 458.56 / 473.39 / 479.76 | 323.34 | 6,495 | 22.38 | 0.53 | 1,402 |
| 3 | `direct-dsync` | 913.63 / 1026.76 / 1156.59 | 600.12 | 3,499 | 22.06 | 0.53 | 702 |
| 16 | `packed` | 464.52 / 486.65 / 520.83 | 328.21 | 34,125 | 23.47 | 0.53 | 1,402 |
| 16 | `aligned` | 461.04 / 483.91 / 537.50 | 327.39 | 34,210 | 23.57 | 0.53 | 1,402 |
| 16 | `direct` | 509.02 / 540.30 / 565.98 | 362.20 | 30,922 | 21.07 | 0.53 | 1,402 |
| 16 | `aligned-dsync` | 461.33 / 488.07 / 536.87 | 331.68 | 33,768 | 23.74 | 0.53 | 1,402 |
| 16 | `direct-dsync` | 929.33 / 1059.67 / 1199.52 | 610.81 | 18,336 | 18.48 | 0.53 | 702 |

| Records/group | Mode | Control | Paired p50 delta (µs) | p50 wins | p99 wins | Completion wins |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | `aligned` | `packed` | +0.54 | 5/10 | 8/10 | 7/10 |
| 3 | `direct` | `packed` | +31.28 | 1/10 | 4/10 | 2/10 |
| 3 | `direct` | `aligned` | +28.78 | 1/10 | 2/10 | 2/10 |
| 3 | `aligned-dsync` | `packed` | +2.83 | 4/10 | 6/10 | 6/10 |
| 3 | `aligned-dsync` | `aligned` | -5.69 | 7/10 | 7/10 | 7/10 |
| 3 | `direct-dsync` | `packed` | +453.51 | 0/10 | 1/10 | 0/10 |
| 3 | `direct-dsync` | `aligned-dsync` | +463.00 | 0/10 | 0/10 | 0/10 |
| 16 | `aligned` | `packed` | +1.26 | 4/10 | 6/10 | 5/10 |
| 16 | `direct` | `packed` | +43.24 | 0/10 | 0/10 | 0/10 |
| 16 | `direct` | `aligned` | +43.56 | 0/10 | 1/10 | 0/10 |
| 16 | `aligned-dsync` | `packed` | +1.40 | 4/10 | 4/10 | 4/10 |
| 16 | `aligned-dsync` | `aligned` | -1.25 | 5/10 | 5/10 | 4/10 |
| 16 | `direct-dsync` | `packed` | +464.81 | 0/10 | 0/10 | 0/10 |
| 16 | `direct-dsync` | `aligned-dsync` | +481.48 | 0/10 | 0/10 | 0/10 |

The end-to-end three- and sixteen-client median targets remain open
in the [matched production workload](../2026-11-30-kv-current-refresh-mixed/README.md).

[Verified summary](summary.json) ·
[Raw samples, probe, runner and analyzer](raw-results.tar.gz)

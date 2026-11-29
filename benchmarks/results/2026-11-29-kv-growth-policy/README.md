# Durable KV capacity growth and commit synchronization

On Raspberry Pi 5 NVMe ext4, folding file extension into the log's
normal commit sync reduced the 16-client atomic batch window from
26.147 to 23.283 ms. A control with 2 MiB initialized before timing
finished in 20.974 ms. Production V3 finished in 21.524 ms. The extra
extension sync accounts for part of the earlier batch slowdown.

## Comparison

The runs use the same Store and scheduler from the
[growing log experiment](../2026-11-29-growing-durable-kv/README.md).
All growing modes start at 256 KiB and keep the independent witness.
Fixed growth rounds the required capacity up to 256 KiB. Doubling
increases it by at least twice the current reserved size, subject to
the 128 MiB fixture cap and the requested size. The reserved control
initializes 2 MiB before the timed window. It incurred no extension
in these cases.

In the early-sync mode, the log synchronizes the extension before
appending the next record. The other three modes leave extension
durability to the commit's log `fdatasync`. The acknowledgement still
requires the log data sync and the independent witness data sync
to succeed, followed by index publication. Linux documents that
`fdatasync` synchronizes metadata required for subsequent data reads,
including a changed file size. The file creation path retains its
initial file and directory synchronization. [Linux fdatasync documentation](https://man7.org/linux/man-pages/man2/fsync.2.html)

Each client wrote a 1,000-key atomic batch or 1,000 individual keys
with immediate reads. Twenty rotated batch rounds and five rotated
mixed rounds covered one, three and 16 clients per mode. The matrix
verified 2,500,000 exact reopened keys and values across 375 runs.
The Python controller and Store ran on CPUs 0–1. This is an
embedded-only isolation experiment. The current stable competitor
comparison is in the [growing log report](../2026-11-29-growing-durable-kv/README.md).

| Workload | Clients | Mode | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| batch | 1 | v3 | 2.207 / 2.242 / 2.263 | 2.246 | 445,137 | 3.9 | 3.21 |
| batch | 1 | fixed-early | 1.546 / 1.728 / 1.920 | 1.584 | 631,262 | 4.5 | 3.50 |
| batch | 1 | fixed-fold | 1.551 / 1.915 / 1.951 | 1.588 | 629,561 | 4.5 | 3.50 |
| batch | 1 | double-fold | 1.541 / 1.566 / 1.569 | 1.581 | 632,567 | 4.5 | 3.50 |
| batch | 1 | reserved | 1.563 / 1.654 / 1.690 | 1.604 | 623,348 | 7.8 | 3.50 |
| batch | 3 | v3 | 4.871 / 5.347 / 6.070 | 5.195 | 577,449 | 8.2 | 4.34 |
| batch | 3 | fixed-early | 5.594 / 7.794 / 10.099 | 6.432 | 466,426 | 9.1 | 4.73 |
| batch | 3 | fixed-fold | 5.381 / 7.697 / 11.434 | 5.866 | 511,428 | 9.1 | 4.72 |
| batch | 3 | double-fold | 5.296 / 6.591 / 27.897 | 5.892 | 509,159 | 9.1 | 4.72 |
| batch | 3 | reserved | 3.704 / 4.604 / 5.166 | 4.609 | 650,919 | 12.0 | 4.68 |
| batch | 16 | v3 | 18.557 / 31.088 / 33.604 | 21.524 | 743,359 | 38.3 | 9.68 |
| batch | 16 | fixed-early | 22.180 / 26.857 / 30.462 | 26.147 | 611,919 | 39.4 | 10.41 |
| batch | 16 | fixed-fold | 20.565 / 24.673 / 31.002 | 23.283 | 687,195 | 39.4 | 10.52 |
| batch | 16 | double-fold | 20.514 / 27.793 / 40.815 | 25.465 | 628,325 | 40.6 | 10.65 |
| batch | 16 | reserved | 18.680 / 24.723 / 36.401 | 20.974 | 762,865 | 41.1 | 10.58 |
| mixed | 16 | v3 | 1.187 / 2.162 / 3.627 | 1221.250 | 13,101 | 202.7 | 8.72 |
| mixed | 16 | fixed-early | 0.590 / 0.739 / 1.315 | 624.456 | 25,622 | 208.0 | 9.44 |
| mixed | 16 | fixed-fold | 0.587 / 1.012 / 1.780 | 619.810 | 25,814 | 207.6 | 9.45 |
| mixed | 16 | double-fold | 0.589 / 1.045 / 2.357 | 616.416 | 25,957 | 207.9 | 9.39 |
| mixed | 16 | reserved | 0.583 / 0.640 / 1.105 | 604.748 | 26,457 | 207.9 | 9.23 |

Latencies pool the per-request samples. Window time, throughput, CPU and
RSS are medians across runs. CPU and RSS cover the benchmark process,
including setup and reopen. Fixed growth with the folded sync reduced
the 16-client batch window by 11.0% compared with early sync and
remained 8.2% above V3. Its 16-client mixed p99 increased from 1.315
to 1.780 ms compared with early sync. The reserved mode's 16-client
batch p99 was 36.401 ms versus 33.604 ms for V3. Reservation adds
1.75 MiB of initialized capacity at creation relative to the growing
modes. The table reports timed windows after initialization.

Separate traced fixtures verified 80,000 reopened keys. The early-sync
log inode made three full sync calls and fixed-fold made one. These
counts include initial file sync. The two removed full syncs correspond
to extensions in that traced early-sync run. Traced output is excluded
from elapsed-time results.

## Recovery and maintenance

Each of the early-sync, fixed-fold and double-fold policies passed 16
recovery cases and checked 1,354 keys on reopen. These cases exercise
growth interruption, ENOSPC, complete and partial pending batch
handling, rollback and injected sync errors on either inode during
growth. Each sync error left the runtime instance poisoned and the
write outcome unknown.

For both fold policies, two more cases stalled each file's commit sync
in turn during growth, then recorded the other file's successful
completion. No application acknowledgement arrived during the stall.
After killing the process, each same-boot reopen verified all 64
complete records including the pending write. Both policies also
backed up the logical log, restored to normal V3, compacted to V3, and
verified all 100 values on both outputs and the reopened source.
Restoration used the 453,804-byte witnessed extent of the 524,288-byte
source file. Compaction reduced it to 412,528 bytes by removing
obsolete history.

The growing format is an experimental build. Physical power-loss
testing, admission and charging for reserved space, and production
format detection remain open. The startup reservation control
demonstrates the cost of growth in the measured fixture. A production
policy still needs to balance latency and disk usage beyond the timed
window.

## Reproduction

Apply the earlier [growing source patch](../2026-11-29-growing-durable-kv/README.md)
at its stated revision followed by this archive's `source.patch`.
Build release examples `durable_kv_write_bench` and `growing_recovery`.
The archived runners expect the scratch fixture layout from the earlier
experiment, including the scoped ENOSPC and EIO injectors. The
[summary.json](summary.json) has all timed cells and control results.
[raw-results.tar.gz](raw-results.tar.gz) includes sample data, source
checksums, fault controllers, syscall traces and binary digests.

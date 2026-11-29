# Combined synchronous boundary writes for KV

This experiment kept the preallocated log and independent commit
boundary. It compared the existing sequence with dispatching the
log's `fdatasync` before the boundary write. A third mode combined the
boundary write and sync in one `pwritev2` call with `RWF_DSYNC` and
dispatched the log sync first. It waited for both results before
publishing and acknowledging the group. Linux specifies
`RWF_DSYNC` as per-write synchronized data I/O for the written
range. [Linux pwritev2 documentation](https://man7.org/linux/man-pages/man2/pwritev2.2.html)

The combined call did not improve the remaining write-median gaps.
The patched code remains in the raw-data archive. The latest
[production benchmark](../2026-11-29-preallocated-ready-wake/README.md)
covers current stable Redis, LMDB and SQLite across embedded and
local TCP paths.

## Paired measurements

Pi 5 NVMe ext4, CPUs 0–1, 2 MiB initialized Store reserve and 8 MiB
ceiling. The 375 rotated cases covered one, three and 16 clients,
mixed writes and reads, atomic 1,000-key batches, and single
requests. Exact reopen verification covered 1,700,800 keys and
values. SQLite 3.54.1 used WAL and FULL synchronization.

| Clients | Mode | Write p50 / p95 / p99 (ms) | Mixed window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | original | 0.474 / 0.492 / 0.520 | 485.406 | 2,060 | 38.8 | 3.09 |
| 1 | legacy | 0.476 / 0.493 / 0.507 | 482.194 | 2,074 | 39.6 | 3.09 |
| 1 | dispatch | 0.474 / 0.491 / 0.519 | 485.275 | 2,061 | 39.2 | 3.09 |
| 1 | dsync | 0.476 / 0.501 / 0.554 | 479.822 | 2,084 | 38.9 | 3.08 |
| 1 | sqlite | 1.108 / 1.428 / 3.499 | 1136.851 | 880 | 81.7 | 4.33 |
| 3 | original | 0.491 / 0.594 / 0.691 | 499.930 | 6,001 | 67.0 | 3.86 |
| 3 | legacy | 0.491 / 0.544 / 0.860 | 512.425 | 5,855 | 80.8 | 3.84 |
| 3 | dispatch | 0.497 / 0.628 / 1.198 | 507.230 | 5,914 | 96.2 | 3.84 |
| 3 | dsync | 0.493 / 0.553 / 0.829 | 503.961 | 5,953 | 66.6 | 3.89 |
| 3 | sqlite | 0.468 / 1.194 / 1.491 | 2193.363 | 1,368 | 98.1 | 5.02 |
| 16 | original | 0.593 / 0.868 / 2.403 | 635.900 | 25,161 | 285.9 | 9.08 |
| 16 | legacy | 0.577 / 0.644 / 0.894 | 590.085 | 27,115 | 207.2 | 9.05 |
| 16 | dispatch | 0.576 / 0.620 / 0.670 | 585.136 | 27,344 | 205.7 | 9.00 |
| 16 | dsync | 0.589 / 0.790 / 1.478 | 626.322 | 25,546 | 239.5 | 9.09 |
| 16 | sqlite | 0.463 / 1.139 / 1.434 | 10254.522 | 1,560 | 623.6 | 9.62 |

Legacy, dispatch and dsync use the same build. Compared with legacy,
dsync lengthened the 16-client mixed window by 6.1% and used about 16%
more CPU. Dispatch reduced that cell's p99 from 0.894 to 0.670 ms and
raised the three-client p99 from 0.860 to 1.198 ms. The combined
call reduced the 16-client batch window from 20.781 to 20.241 ms,
with p99 rising from 29.577 to 32.766 ms. The resource readings
include setup and reopen. The [summary](summary.json) has all cells.

## Fault and syscall evidence

The combined-call trace contained 1,705 synchronous boundary writes
and 1,705 log data syncs. Three traced runs verified 48,000 reopened
keys. Injected EINTR in the boundary syscall was retried and the
write acknowledged. EIO on either inode returned an unknown outcome
and poisoned the runtime instance. For each case, two later opens
checked 64 keys after removing the fault. These are same-boot
fault controls. Physical power-loss qualification remains open.

## Reproduction

Apply the archived generator to the preallocated and witness sources
from `874774e0`, build the release example with the
[version-pinned amalgamation](../2026-11-29-current-durable-kv/README.md),
and run the archived matrix and fault controllers on a disposable
NVMe fixture. The [raw archive](raw-results.tar.gz) includes the
generated sources, sample data, traces, and binary digests.

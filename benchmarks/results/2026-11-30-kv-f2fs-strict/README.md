# Durable KV on strict F2FS and ext4 on Pi 5

Two disposable 512 MiB direct-I/O loop images used the same
Pi 5 NVMe ext4 backing partition. The mount namespace was
private. The control image used ext4 `data=ordered`. F2FS used
16 KiB blocks, `fsync_mode=strict`, cache barriers and default
adaptive allocation. Both used `noatime` and disabled discard.
The published kernel has 16 KiB pages. Its first mount attempt
rejected the Bookworm formatter's 4 KiB image. The successful
run built upstream f2fs-tools at
`83fd39a184df96db5def895ddc55bf68e720ef76` and formatted with
`-b 16384`. Both images were detached and removed after the run.
[F2FS mount options](https://docs.kernel.org/filesystems/f2fs.html)
· [Upstream formatter](https://git.kernel.org/pub/scm/linux/kernel/git/jaegeuk/f2fs-tools.git/commit/?id=83fd39a184df96db5def895ddc55bf68e720ef76)

The same packed EMDA and SQLite executables ran on both images
on CPUs 0–1. EMDA used the preallocated Store and waited for
both independent file syncs. SQLite 3.54.1 used WAL/FULL
and a 15-second busy timeout. Each client wrote 1,000 distinct
keys with immediate readback. The four conditions rotated
over four rounds at both three and sixteen clients. All
**32 cases verified 304,000 exact pairs** after reopening.
Percentiles pool each condition's samples. Window, CPU and
peak RSS use round medians. CPU and RSS include setup through
verification.

| Clients | Engine and filesystem | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA ext4 | 528.46 / 1,185.07 / 1,285.37 | 1.61 / 3.00 / 4.28 | 641.80 | 4,674 | 0.073 | 3.55 |
| 3 | EMDA F2FS | 645.28 / 2,175.70 / 3,679.84 | 1.63 / 4.41 / 6.54 | 907.08 | 3,307 | 0.087 | 3.55 |
| 3 | SQLite ext4 | 515.24 / 2,284.33 / 2,713.85 | 5.00 / 11.65 / 18.19 | 2,711.03 | 1,107 | 0.113 | 5.11 |
| 3 | SQLite F2FS | 554.61 / 1,274.46 / 1,582.74 | 5.11 / 10.57 / 16.22 | 2,236.38 | 1,341 | 0.128 | 5.11 |
| 16 | EMDA ext4 | 589.78 / 1,245.42 / 1,347.70 | 1.31 / 12.93 / 35.50 | 712.27 | 22,463 | 0.192 | 7.09 |
| 16 | EMDA F2FS | 681.98 / 1,361.42 / 2,006.96 | 1.41 / 5.43 / 35.48 | 828.93 | 19,302 | 0.211 | 7.09 |
| 16 | SQLite ext4 | 475.91 / 1,639.72 / 2,047.59 | 4.72 / 10.55 / 17.11 | 12,205.13 | 1,311 | 0.537 | 10.12 |
| 16 | SQLite F2FS | 542.42 / 1,247.03 / 1,526.05 | 5.04 / 10.31 / 15.89 | 11,269.64 | 1,420 | 0.623 | 9.59 |

| Clients | Variant | Reference | Paired p50 / p99 change (µs) | Paired window change (ms) | p50 / p99 / window wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | EMDA ext4 | SQLite ext4 | +12.54 / -1216.85 | -2,069.23 | 0/4 / 4/4 / 4/4 |
| 3 | EMDA F2FS | SQLite F2FS | +77.52 / +1976.22 | -1,320.14 | 0/4 / 1/4 / 4/4 |
| 3 | EMDA F2FS | EMDA ext4 | +106.73 / +2488.72 | +284.03 | 0/4 / 1/4 / 0/4 |
| 3 | SQLite F2FS | SQLite ext4 | +46.94 / -1018.94 | -498.15 | 0/4 / 4/4 / 4/4 |
| 16 | EMDA ext4 | SQLite ext4 | +112.32 / -652.68 | -11,492.86 | 0/4 / 4/4 / 4/4 |
| 16 | EMDA F2FS | SQLite F2FS | +137.16 / +226.15 | -10,402.09 | 0/4 / 2/4 / 4/4 |
| 16 | EMDA F2FS | EMDA ext4 | +92.96 / +477.80 | +118.75 | 0/4 / 1/4 / 0/4 |
| 16 | SQLite F2FS | SQLite ext4 | +68.13 / -509.67 | -916.91 | 0/4 / 4/4 / 4/4 |

F2FS raised the paired EMDA write median by 106.73 µs at
three clients and 92.96 µs at sixteen. At sixteen clients it
raised the paired EMDA p99 by 477.80 µs and reduced throughput
from 22,463 to 19,302 keys/s. F2FS improved SQLite's p99 and
completion time while raising its write median. EMDA still
finished each paired workload sooner on both images. SQLite
won every write median at both client counts, with a larger
paired median lead on F2FS.

This comparison covers two nested filesystems with their
stated block sizes and options. It verifies clean reopens
on the same boot. It does not describe native F2FS or validate
power cuts on F2FS. The native ext4 benchmark remains the
competitive baseline.

[Summary and paired measurements](summary.json) · [Raw samples,
formatter build and fixture replay](raw-results.tar.gz)

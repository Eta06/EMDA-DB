# Durable KV on Btrfs and ext4 loop images on Pi 5

Two disposable 512 MiB direct-I/O loop devices were backed by
the same native Pi 5 NVMe ext4 partition. Both filesystems used
16 KiB blocks. The ext4 image used ordered journaling. Btrfs
used copy-on-write, CRC32C, a single data profile and duplicate
metadata on the one device. The Pi's mount namespace was
private. Both images were detached and removed after each
attempt. The production mount configuration was unchanged.

Each case used the same pinned packed EMDA preallocated
Store or embedded SQLite 3.54.1 binary on CPUs 0–1.
EMDA waited for both log and boundary syncs. SQLite used
WAL/FULL and a 15-second busy timeout. Each client wrote
1,000 distinct values with immediate readback.

All four three-client rotations and the first two sixteen-client
cases verified **80,000 exact pairs across 18 reopens**.
SQLite reached its busy timeout in the first sixteen-client
Btrfs case. The retry rebuilt the disposable images, validated
and retained the 18-case prefix, and stopped at the same case
with the same timeout. The incomplete sixteen-client cells
appear below only as individual observations. No sixteen-client
cross-filesystem comparison is reported.

Percentiles pool samples across the completed rounds within
each cell. CPU and peak RSS cover setup through verification.

| Clients | Engine and filesystem | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA Btrfs | 3,221.57 / 4,449.10 / 8,222.37 | 2.59 / 8.09 / 11.78 | 3,209.01 | 935 | 0.314 | 3.55 |
| 3 | EMDA ext4 | 583.74 / 1,259.50 / 2,853.70 | 1.54 / 5.20 / 8.59 | 712.57 | 4,210 | 0.062 | 3.56 |
| 3 | SQLite Btrfs | 1,794.96 / 2,568.31 / 5,513.19 | 6.74 / 18.74 / 25.17 | 5,164.52 | 581 | 0.474 | 5.11 |
| 3 | SQLite ext4 | 554.89 / 2,427.29 / 4,038.31 | 4.91 / 15.59 / 23.15 | 3,169.07 | 947 | 0.120 | 5.09 |
| 16 | EMDA Btrfs | 2,965.47 / 4,001.16 / 7,685.81 | 1.52 / 11.13 / 37.65 | 3,089.11 | 5,179 | 0.439 | 7.09 |
| 16 | SQLite ext4 | 546.07 / 1,819.88 / 2,446.31 | 5.00 / 11.72 / 22.26 | 13,822.86 | 1,158 | 0.589 | 10.09 |

| Clients | Variant | Reference | Paired p50 / p99 change (µs) | Paired window change (ms) | p50 / p99 / window wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | EMDA ext4 | SQLite ext4 | +23.92 / -2775.55 | -2,468.00 | 0/4 / 3/4 / 4/4 |
| 3 | EMDA Btrfs | SQLite Btrfs | +1691.83 / +2393.82 | -2,047.61 | 0/4 / 1/4 / 4/4 |
| 3 | EMDA Btrfs | EMDA ext4 | +2555.70 / +6872.35 | +2,507.94 | 0/4 / 1/4 / 0/4 |
| 3 | SQLite Btrfs | SQLite ext4 | +905.28 / +1702.99 | +2,077.02 | 0/4 / 0/4 / 0/4 |

At three clients, Btrfs raised EMDA's paired write median
by 2,555.70 µs against ext4 and lost every paired completion.
EMDA still completed every paired three-client Btrfs workload
sooner than SQLite on Btrfs. SQLite led all Btrfs write medians
at that client count. These results cover the disposable nested
filesystem and clean reopens.

[Verified prefix and timing summary](summary.json) ·
[Raw samples, both attempts and replay](raw-results.tar.gz)

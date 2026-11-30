# Durable KV on matched XFS and ext4 fixtures on Pi 5

Both 512 MiB images used 4 KiB filesystem blocks and separate
direct-I/O loop devices backed by the same Pi 5 NVMe ext4
partition. The ext4 control used `data=ordered`. XFS used
the normal format and recovery options, with the default
internal journal and metadata CRCs. Both mounts used
`noatime` and disabled discard. Mounts were private to the
runner. The formatter and its dependencies were extracted
from Debian packages into the fixture directory. No package
installation or change to the host mount configuration was
needed.

The same packed EMDA and SQLite executables ran on both images
on CPUs 0–1. EMDA used the preallocated Store and awaited
independent synchronization of log and commit boundary.
SQLite 3.54.1 used WAL/FULL and a 15-second busy timeout.
Every client wrote and immediately read 1,000 single keys.
Four rotated rounds at three and sixteen clients yielded
**32 cases and 304,000 exact reopened pairs**.

Percentiles pool each cell's samples. The write window, CPU
and peak RSS columns use round medians. CPU and RSS include
setup through exact reopen verification.

| Clients | Engine and filesystem | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA ext4 | 514.42 / 1,145.76 / 1,193.00 | 1.50 / 1.87 / 2.57 | 622.11 | 4,822 | 0.064 | 3.55 |
| 3 | EMDA XFS | 527.42 / 1,178.65 / 1,268.98 | 1.67 / 2.72 / 3.54 | 635.66 | 4,719 | 0.067 | 3.55 |
| 3 | SQLite ext4 | 518.18 / 2,292.24 / 2,519.24 | 5.13 / 10.83 / 16.76 | 2,776.64 | 1,080 | 0.113 | 5.11 |
| 3 | SQLite XFS | 519.66 / 2,265.48 / 2,557.23 | 5.65 / 12.43 / 18.37 | 3,214.24 | 933 | 0.123 | 5.11 |
| 16 | EMDA ext4 | 592.16 / 1,282.85 / 2,302.20 | 1.37 / 16.35 / 35.22 | 714.72 | 22,386 | 0.197 | 7.09 |
| 16 | EMDA XFS | 638.03 / 1,511.48 / 2,549.85 | 1.78 / 10.76 / 40.78 | 804.11 | 19,898 | 0.255 | 7.38 |
| 16 | SQLite ext4 | 489.05 / 1,672.00 / 2,476.27 | 4.78 / 19.83 / 24.67 | 12,511.21 | 1,279 | 0.603 | 10.12 |
| 16 | SQLite XFS | 480.24 / 2,140.38 / 2,683.94 | 4.85 / 16.41 / 23.93 | 13,086.77 | 1,223 | 0.616 | 10.11 |

| Clients | Variant | Reference | Paired p50 / p99 change (µs) | Paired window change (ms) | p50 / p99 / window wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | EMDA ext4 | SQLite ext4 | -2.67 / -1220.56 | -2,160.80 | 2/4 / 4/4 / 4/4 |
| 3 | EMDA XFS | SQLite XFS | +18.57 / -1344.77 | -2,578.99 | 1/4 / 4/4 / 4/4 |
| 3 | EMDA XFS | EMDA ext4 | +5.23 / +44.31 | +15.13 | 0/4 / 0/4 / 0/4 |
| 3 | SQLite XFS | SQLite ext4 | -2.44 / +148.04 | +249.81 | 2/4 / 1/4 / 1/4 |
| 16 | EMDA ext4 | SQLite ext4 | +98.55 / -848.34 | -11,775.74 | 0/4 / 3/4 / 4/4 |
| 16 | EMDA XFS | SQLite XFS | +153.73 / -719.02 | -12,325.48 | 0/4 / 3/4 / 4/4 |
| 16 | EMDA XFS | EMDA ext4 | +49.70 / +659.39 | +98.60 | 1/4 / 1/4 / 1/4 |
| 16 | SQLite XFS | SQLite ext4 | -9.93 / +530.92 | +521.50 | 3/4 / 1/4 / 1/4 |

XFS raised the paired EMDA write median by 5.23 µs at three
clients and 49.70 µs at sixteen. At sixteen clients the paired
p99 rose by 659.39 µs, and median throughput fell from 22,386
to 19,898 keys/s. EMDA still led every paired completion against
SQLite on both filesystems. On XFS, SQLite led the write median
in three of four three-client rounds and every sixteen-client
round. XFS increased both paired median gaps relative to the
same-rotation ext4 controls. The three-client lead on the ext4
image was 2.67 µs by median paired difference, with two wins in
four rounds.

This trial covers two nested filesystems on a common backing
volume and clean reopens on the same boot. The native
[Pi ext4 match](../2026-11-30-kv-packed-current/README.md#pinned-single-key-comparison-on-pi-5)
remains the competitive baseline. Both images were detached
and removed. No deploy or engine change was made.

[Summary and paired results](summary.json) · [Raw samples,
package pins and fixture replay](raw-results.tar.gz)

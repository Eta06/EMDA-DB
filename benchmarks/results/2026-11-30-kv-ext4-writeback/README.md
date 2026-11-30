# Durable KV with ext4 ordered and writeback journals on Pi 5

Two 512 MiB ext4 images with identical 4 KiB block and journal
geometry ran on separate direct-I/O loop devices backed by
the same Pi 5 NVMe ext4 partition. The control used
`data=ordered`. The other used `data=writeback`. In writeback
mode ext4 does not order regular file data ahead of the journal
commit. Both mounts used `noatime`, disabled discard and
retained default write barriers.
[Linux ext4 journaling modes](https://docs.kernel.org/admin-guide/ext4.html)

EMDA used the same packed preallocated Store executable for
both mounts and still awaited independent log and boundary
syncs. SQLite 3.54.1 used the same embedded binary with
WAL/FULL and a 15-second busy timeout. Both ran on CPUs 0–1.
Each client wrote and immediately read 1,000 distinct keys.
Four rotated rounds at three and sixteen clients produced
**32 cases with 304,000 exact reopened pairs**.

The table labels `ext4` and `writeback` refer to two modes of
the same filesystem. Percentiles pool samples. Window, CPU
and RSS use medians across rounds. CPU and RSS cover setup
through verification.

| Clients | Engine and journal mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA ext4 | 523.54 / 1,159.00 / 1,215.52 | 1.48 / 1.80 / 2.48 | 624.43 | 4,804 | 0.063 | 3.55 |
| 3 | EMDA writeback | 522.46 / 1,177.53 / 1,259.72 | 1.52 / 2.31 / 3.06 | 629.67 | 4,764 | 0.062 | 3.55 |
| 3 | SQLite ext4 | 518.79 / 2,294.14 / 2,796.60 | 4.61 / 17.89 / 23.61 | 2,639.15 | 1,137 | 0.113 | 5.10 |
| 3 | SQLite writeback | 524.35 / 2,288.81 / 3,777.60 | 4.68 / 20.31 / 25.18 | 2,817.97 | 1,065 | 0.132 | 5.11 |
| 16 | EMDA ext4 | 612.44 / 1,280.16 / 1,590.90 | 1.37 / 12.93 / 38.31 | 738.27 | 21,672 | 0.195 | 7.09 |
| 16 | EMDA writeback | 599.31 / 1,248.85 / 1,325.48 | 1.39 / 18.78 / 37.87 | 704.77 | 22,702 | 0.191 | 7.09 |
| 16 | SQLite ext4 | 485.94 / 1,684.46 / 2,330.11 | 4.78 / 16.13 / 23.67 | 12,483.55 | 1,282 | 0.609 | 10.12 |
| 16 | SQLite writeback | 487.96 / 1,693.68 / 2,914.59 | 4.82 / 18.83 / 25.93 | 12,577.03 | 1,272 | 0.632 | 10.12 |

| Clients | Variant | Reference | Paired p50 / p99 change (µs) | Paired window change (ms) | p50 / p99 / window wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | EMDA ext4 | SQLite ext4 | +18.94 / -1147.78 | -2,009.52 | 2/4 / 4/4 / 4/4 |
| 3 | EMDA writeback | SQLite writeback | -8.35 / -2226.80 | -2,167.01 | 3/4 / 4/4 / 4/4 |
| 3 | EMDA writeback | EMDA ext4 | -4.30 / +5.09 | +2.23 | 3/4 / 2/4 / 2/4 |
| 3 | SQLite writeback | SQLite ext4 | +23.63 / +1232.94 | +157.51 | 1/4 / 1/4 / 1/4 |
| 16 | EMDA ext4 | SQLite ext4 | +117.04 / -811.59 | -11,745.27 | 0/4 / 4/4 / 4/4 |
| 16 | EMDA writeback | SQLite writeback | +110.34 / -879.96 | -11,872.26 | 0/4 / 4/4 / 4/4 |
| 16 | EMDA writeback | EMDA ext4 | -21.38 / -42.60 | -32.78 | 2/4 / 2/4 / 2/4 |
| 16 | SQLite writeback | SQLite ext4 | -4.16 / -19.69 | +3.91 | 3/4 / 2/4 / 2/4 |

Writeback reduced EMDA's paired median by 4.30 µs at three
clients and 21.38 µs at sixteen. At sixteen it won two of
four paired medians against ordered EMDA and reduced the
median write window from 738 to 705 ms. SQLite led every
sixteen-client write median on both mounts. Its paired median
lead in writeback mode was 110.34 µs.

At three clients in writeback mode, EMDA led three of four
SQLite medians by a median paired difference of 8.35 µs.
SQLite's three-client median was 23.63 µs higher with
writeback than ordered, while EMDA's improvement was smaller.
EMDA led all paired completion and write-p99 comparisons
against SQLite. These short loop-image results measure
sensitivity to journal policy. The native ext4 target and
power-loss evidence require the native configuration and
separate validation. Default engine and filesystem settings
were retained. Both images were detached and removed.

The first invocation stopped before formatting because the
formatter was outside the non-root shell's PATH. The timing
run used its absolute path and completed all cases.

[Verified and paired measurements](summary.json) · [Raw
samples, mount evidence and replay](raw-results.tar.gz)

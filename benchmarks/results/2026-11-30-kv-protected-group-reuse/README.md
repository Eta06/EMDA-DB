# Reuse the commit group buffer on Pi 5

The reuse mode keeps the drained commit-group vector's capacity
between flushes. It allocates batch-update slots only for actual
atomic batch records. Preparation and publication still visit every
entry in order. The independent boundary and log are synchronized
before index publication or acknowledgment. Tree and reuse run
the same executable. Prior uses the preceding independent-witness
binary. The pending-key view stays off in both modes.

Seven rotations at three and sixteen clients ran on Pi 5 NVMe
ext4 and CPUs 0–1. Each client issued 1,000 durable writes and
checked immediate reads. Embedded SQLite 3.54.1 used WAL/FULL
and a 15-second busy timeout. All 56 cases verified 532,000 exact
key/value pairs after reopen. Warnings-denied all-target Clippy and
56 tests passed, including atomic batches, read-set validation,
boundary recovery and waiter wakeups. CPU and peak RSS cover
setup, the timed workload and reopen verification.

The last table gives median and range for whole-device counters
read before and after each case. These counts include setup,
verification and any unrelated I/O over the same interval.
Linux may coalesce flush requests. The counter measures flushes
the device completed. [Linux kernel I/O statistics](https://docs.kernel.org/admin-guide/iostats.html)

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 497.26 / 1105.98 / 2051.33 | 1.59 / 5.35 / 9.17 | 527.42 | 5,688 | 0.084 | 3.52 |
| 3 | tree | 494.26 / 838.92 / 1816.94 | 1.61 / 6.59 / 9.11 | 496.89 | 6,038 | 0.069 | 3.52 |
| 3 | reuse | 489.50 / 658.33 / 1277.44 | 1.46 / 5.13 / 9.72 | 512.47 | 5,854 | 0.066 | 3.50 |
| 3 | sqlite | 504.78 / 1196.76 / 1644.37 | 4.46 / 16.93 / 22.11 | 2,214.93 | 1,354 | 0.109 | 5.06 |
| 16 | prior | 550.83 / 654.50 / 1180.48 | 1.37 / 16.96 / 34.00 | 561.55 | 28,492 | 0.189 | 7.17 |
| 16 | tree | 553.55 / 782.59 / 1445.44 | 1.37 / 14.30 / 34.20 | 569.64 | 28,088 | 0.194 | 6.77 |
| 16 | reuse | 546.79 / 617.72 / 1045.03 | 1.33 / 17.37 / 34.35 | 560.92 | 28,525 | 0.190 | 6.72 |
| 16 | sqlite | 461.24 / 1129.46 / 1413.94 | 4.30 / 14.94 / 21.96 | 10,237.13 | 1,563 | 0.596 | 10.14 |

| Clients | Reuse against | Write p50 wins | Write p99 wins | Completion wins | Median paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 5/7 | 2/7 | 5/7 | -13.61 |
| 3 | tree | 4/7 | 4/7 | 4/7 | -4.70 |
| 3 | sqlite | 1/7 | 6/7 | 7/7 | +13.80 |
| 16 | prior | 4/7 | 4/7 | 5/7 | -5.13 |
| 16 | tree | 3/7 | 3/7 | 3/7 | +5.76 |
| 16 | sqlite | 0/7 | 6/7 | 7/7 | +82.81 |

| Clients | Mode | Writes | 512-byte sectors written | Flushes | Flush time (ms) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 4,022 (4,018–4,142) | 21,192 (21,024–21,568) | 2,009 (2,007–2,069) | 694 (572–1,146) |
| 3 | tree | 4,025 (4,018–4,115) | 21,048 (21,032–21,616) | 2,010 (2,007–2,055) | 738 (533–833) |
| 3 | reuse | 4,018 (4,018–4,046) | 21,032 (21,024–21,264) | 2,007 (2,007–2,021) | 667 (444–824) |
| 3 | sqlite | 7,128 (7,107–7,261) | 106,512 (100,040–109,224) | 3,022 (3,019–3,028) | 1,271 (1,252–1,278) |
| 16 | prior | 4,034 (4,026–4,159) | 23,448 (23,424–23,960) | 2,015 (2,011–2,077) | 669 (655–697) |
| 16 | tree | 4,038 (4,026–4,165) | 23,472 (23,432–23,984) | 2,017 (2,011–2,080) | 644 (593–688) |
| 16 | reuse | 4,026 (4,018–4,166) | 23,424 (23,400–24,032) | 2,011 (2,007–2,081) | 664 (643–717) |
| 16 | sqlite | 34,960 (34,790–35,088) | 422,656 (413,088–431,072) | 16,092 (16,087–16,114) | 6,665 (6,638–6,736) |

At three clients the reuse candidate's pooled write median was
489.50 µs versus SQLite's 504.78 µs. SQLite won six of the seven
paired medians by a median 13.80 µs. At sixteen clients, reuse
lowered pooled write p50 and p99 against tree, with only three
paired wins on each. The paired p50 delta was +5.76 µs. Reuse
improved pooled p99 and completion against the earlier binary,
and it won completion against SQLite in all fourteen rounds.
Both paired and pooled results are retained here. The cohort
ordering and NVMe activity changed between rounds.

At sixteen clients the reuse and tree medians were 2,011 and 2,017
physical flush completions per case. SQLite's was 16,092. These
counts are consistent with EMDA sharing durability work across
requests. They cannot attribute a physical flush to an individual
write. SQLite retained the lowest concurrent median in the paired
comparison. The timing evidence leaves group-buffer reuse experimental.

[Summary and paired differences](summary.json) · [Raw samples and source](raw-results.tar.gz)

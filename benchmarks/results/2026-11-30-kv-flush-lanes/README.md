# Concurrent independent flush lanes on Pi 5

This synthetic diagnostic writes distinct records across one, two,
or four independent preallocated ext4 files on the same Pi 5 NVMe
device. Each lane writes its next record range and a fixed marker,
then completes one `fdatasync`. Each case fixes total work at 16,000
synthetic 112-byte records. Thus the commit unit contains sixteen,
eight, or four records as the number of workers increases. The
free mode lets lanes run independently. The lockstep mode waits
at a barrier after each set of durable writes.

Seven rotating rounds used CPUs 0–1. After closing all files, the
42 cases reopened and verified 672,000 exact records and 98 final
markers. Latency samples cover positioned writes and sync. Wall
measures the complete timed window and includes the barrier where
enabled. CPU and RSS include setup and verification. The fixture
contains no database coordinator, cross-lane transaction, or
power interruption.

| Lanes | Policy | Per-lane p50 / p95 / p99 (µs) | Wall (ms) | Records/s | CPU (ms) | Peak RSS (MiB) | P50 wins vs one lane |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | lockstep | 447.67 / 467.46 / 477.48 | 456.48 | 35,051 | 26.53 | 0.53 | 0/7 |
| 1 | free | 446.43 / 467.63 / 478.39 | 453.05 | 35,316 | 23.11 | 0.53 | 0/7 |
| 2 | lockstep | 473.22 / 501.07 / 518.50 | 497.27 | 32,176 | 44.66 | 1.03 | 0/7 |
| 2 | free | 478.69 / 498.37 / 513.94 | 487.75 | 32,804 | 38.13 | 0.53 | 0/7 |
| 4 | lockstep | 529.35 / 570.68 / 600.37 | 579.14 | 27,627 | 69.80 | 1.03 | 0/7 |
| 4 | free | 1285.69 / 1335.93 / 1373.13 | 1248.89 | 12,811 | 77.29 | 1.03 | 0/7 |

Both policies had the highest record throughput with one lane.
Free-running two lanes raised pooled write-plus-sync p50 from
446.43 to 478.69 µs, and four raised it to 1,285.69 µs. The result
gives no storage-level speed evidence for independently syncing
multiple smaller groups on this device. It does not test spatial
placement, multiple devices, or isolation in a multi-log engine.

[Summary and paired differences](summary.json) · [Raw results and source](raw-results.tar.gz)

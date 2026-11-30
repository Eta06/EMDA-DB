# Sequential placement of durable KV boundaries

On Pi 5 NVMe ext4, a file-level probe writes synthetic log
records and a 36-byte boundary on separate inodes. The fixed
mode overwrites the boundary. Reserved slots write each boundary
to its own successive offset in a preinitialized file. Append
writes each at the current end of a growing file. Every iteration
waits for both fdatasync calls.

Nine rotated rounds at each group size used CPUs 0–1 and 1,000
groups per case. All 54 cases reopened and verified **513,000
log records and 36,018 boundary values** byte-for-byte. For the
fixed mode, only the final boundary exists after close. CPU and
RSS cover setup through verification. Device counters include
setup and other device activity.

| Records per group | Placement | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | RSS (KiB) | Flushes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | fixed | 461.02 / 482.63 / 512.30 | 467.34 | 6,419 | 32.31 | 544 | 2,002 |
| 3 | reserved slots | 461.67 / 552.15 / 591.95 | 480.95 | 6,238 | 31.79 | 544 | 2,002 |
| 3 | append | 1094.54 / 1583.30 / 1730.33 | 1117.08 | 2,686 | 30.63 | 1056 | 2,004 |
| 16 | fixed | 468.72 / 535.39 / 580.78 | 470.57 | 34,001 | 38.45 | 544 | 2,002 |
| 16 | reserved slots | 465.67 / 487.63 / 538.05 | 470.83 | 33,982 | 38.34 | 544 | 2,002 |
| 16 | append | 1086.28 / 1592.98 / 2050.20 | 1100.55 | 14,538 | 36.72 | 544 | 2,002 |

| Records per group | Placement | Paired p50 change vs fixed (µs) | p50 wins | p99 wins | Completion wins |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | reserved slots | +1.83 | 4/9 | 5/9 | 5/9 |
| 3 | append | +626.31 | 0/9 | 0/9 | 0/9 |
| 16 | reserved slots | −4.04 | 6/9 | 4/9 | 5/9 |
| 16 | append | +614.13 | 0/9 | 0/9 | 0/9 |

Reserved slots moved sixteen-record p50 down by about four
microseconds with essentially the same throughput and increased
the three-record pooled p99. A growing boundary file lost every
paired comparison. This fixture verifies clean reopen of the bytes
it writes. It does not qualify efficient recovery of the newest
boundary, retention limits, or interruption handling for an engine
layout. The engine keeps its fixed boundary.

[Verified measurements](summary.json) ·
[Exact samples, probe, build log and analyzer](raw-results.tar.gz).

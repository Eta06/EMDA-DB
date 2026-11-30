# Sector-sized writes with two independent durable syncs

This file-level diagnostic follows the [4 KiB aligned sync
trial](../2026-11-30-kv-paired-dsync/README.md). It writes a new
log slot and updates a fixed boundary slot on separate
initialized files in parallel. The buffered controls wait
for each file's data sync. The synchronous-write modes use
`O_DSYNC` on both descriptors and wait for both writes to finish.
The log carries three or sixteen synthetic 93-byte records per
iteration. Aligned variants use log writes of 512 or 1,536 bytes
and a 512-byte marker, or use the 4 KiB control on both files.

Five rotated rounds per group ran on AydinServer x86-64 ext4
and on Raspberry Pi 5 NVMe ext4, with CPUs 0–1 on both.
The **100 cases verified 48,000 exact log slots and 100 final
boundary slots** after reopen. This diagnostic checks the
file operations and clean reopen under those conditions.

At sixteen records on Pi, 512-byte-aligned direct synchronous
I/O raised the paired median by 104.94 µs against the equally
sized buffered control. It lost all five pairs at both record
counts. On Aydin it raised the sixteen-record paired median
by 62.35 µs. The Pi buffered synchronous-write mode using
sector sizes moved the paired sixteen-record median by
+1.79 µs and won two of five. Neither result supports
changing the current durability path.

| Host | Group | Mode | Log / marker bytes | p50 / p95 / p99 (µs) | Window (ms) | Groups/s | CPU (ms) | Peak RSS (MiB) | p50 wins vs sector buffered | Paired p50 change (µs) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Aydin | 3 | small-buffered | 279 / 36 | 529.70 / 730.98 / 1260.49 | 297.81 | 1,612 | 102.37 | 17.57 | 4/5 | -4.03 |
| Aydin | 3 | sector-buffered | 512 / 512 | 541.52 / 1315.62 / 5941.83 | 300.54 | 1,597 | 104.27 | 17.43 | 0/5 | +0.00 |
| Aydin | 3 | sector-dsync | 512 / 512 | 531.81 / 828.46 / 2011.80 | 301.81 | 1,590 | 98.69 | 17.49 | 4/5 | -7.64 |
| Aydin | 3 | sector-direct-dsync | 512 / 512 | 599.34 / 783.12 / 1657.98 | 333.32 | 1,440 | 98.62 | 17.56 | 1/5 | +64.63 |
| Aydin | 3 | 4k-direct-dsync | 4096 / 4096 | 532.79 / 727.83 / 1184.00 | 302.49 | 1,587 | 101.03 | 17.50 | 3/5 | -9.46 |
| Aydin | 16 | small-buffered | 1488 / 36 | 528.44 / 685.56 / 1555.98 | 298.02 | 1,611 | 100.98 | 18.00 | 2/5 | +0.54 |
| Aydin | 16 | sector-buffered | 1536 / 512 | 523.07 / 675.29 / 1500.60 | 299.35 | 1,603 | 97.01 | 17.75 | 0/5 | +0.00 |
| Aydin | 16 | sector-dsync | 1536 / 512 | 528.55 / 701.50 / 1524.07 | 296.44 | 1,619 | 97.31 | 17.75 | 1/5 | +1.82 |
| Aydin | 16 | sector-direct-dsync | 1536 / 512 | 587.75 / 1078.82 / 3389.64 | 320.23 | 1,499 | 96.90 | 17.75 | 0/5 | +62.35 |
| Aydin | 16 | 4k-direct-dsync | 4096 / 4096 | 521.44 / 655.81 / 1441.52 | 296.93 | 1,617 | 96.95 | 17.75 | 4/5 | -2.97 |
| Pi 5 | 3 | small-buffered | 279 / 36 | 488.26 / 534.92 / 701.76 | 238.36 | 2,014 | 80.78 | 17.22 | 3/5 | -8.03 |
| Pi 5 | 3 | sector-buffered | 512 / 512 | 490.48 / 589.31 / 675.11 | 240.56 | 1,995 | 92.55 | 17.22 | 0/5 | +0.00 |
| Pi 5 | 3 | sector-dsync | 512 / 512 | 485.70 / 530.94 / 880.02 | 234.98 | 2,043 | 78.77 | 16.72 | 2/5 | +0.23 |
| Pi 5 | 3 | sector-direct-dsync | 512 / 512 | 600.24 / 712.18 / 764.55 | 289.98 | 1,655 | 70.73 | 16.72 | 0/5 | +103.15 |
| Pi 5 | 3 | 4k-direct-dsync | 4096 / 4096 | 602.61 / 676.15 / 805.74 | 296.02 | 1,622 | 75.14 | 17.22 | 0/5 | +106.26 |
| Pi 5 | 16 | small-buffered | 1488 / 36 | 495.89 / 620.52 / 1096.61 | 248.25 | 1,934 | 95.48 | 17.22 | 1/5 | +1.42 |
| Pi 5 | 16 | sector-buffered | 1536 / 512 | 494.41 / 604.02 / 1602.66 | 243.40 | 1,972 | 81.41 | 17.72 | 0/5 | +0.00 |
| Pi 5 | 16 | sector-dsync | 1536 / 512 | 490.50 / 528.52 / 644.39 | 237.49 | 2,021 | 80.48 | 17.22 | 2/5 | +1.79 |
| Pi 5 | 16 | sector-direct-dsync | 1536 / 512 | 596.57 / 643.37 / 734.83 | 288.37 | 1,665 | 71.88 | 17.22 | 0/5 | +104.94 |
| Pi 5 | 16 | 4k-direct-dsync | 4096 / 4096 | 602.96 / 696.28 / 758.18 | 290.83 | 1,650 | 74.44 | 17.22 | 0/5 | +115.35 |

CPU and RSS include setup through clean reopen verification.
[Aydin results](aydin-summary.json) · [Pi results](pi-summary.json) ·
[Raw matrices, runner and verifier](raw-results.tar.gz).

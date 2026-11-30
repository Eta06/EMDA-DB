# Per-file ext4 data journaling on Pi 5 NVMe

The Pi 5 ran Linux 6.12.47 on its native NVMe ext4 filesystem
with CPUs 0–1. Each experimental fixture directory was marked
with `chattr +j`. Its files inherited the journal flag. The ext4
mount options, store binaries, and flush protocol were identical
between EMDA variants. The experimental directories were temporary.

## Two-file write and sync diagnostic

The probe preallocates separate log and boundary files. It writes
a 112-byte synthetic record per group member and a 36-byte boundary.
A worker runs log `fdatasync` in parallel with the marker's
`fdatasync`. Both calls must return before the next group. The
probe checks that the files have distinct inodes and verifies the
`j` flag on both immediately after the run.

Seven paired rounds per size, 700 groups per case. Reopen checked
**186,200 records and 28 final boundaries** byte-for-byte. CPU and
peak RSS include setup and verification.

| Group | File mode | Write and sync p50 / p95 / p99 (µs) | Groups/s | CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | Default | 468.83 / 497.57 / 540.26 | 2,107 | 23.55 | 11.13 |
| 3 | Journal | 458.69 / 494.39 / 540.61 | 2,165 | 23.45 | 11.13 |
| 16 | Default | 472.22 / 497.04 / 528.35 | 2,064 | 27.99 | 11.63 |
| 16 | Journal | 470.19 / 500.67 / 561.81 | 2,034 | 27.76 | 11.63 |

Median paired p50 changed by −8.11 µs at three records
(7/7 journal wins) and −3.85 µs at sixteen (5/7).
The sixteen-record pooled p99 rose by 33.46 µs.

## Embedded engine comparison

The packed EMDA binary was identical in both modes. Each client
wrote 1,000 single keys and read its own writes back immediately.
The journal variant added the flag solely on its disposable
`TMPDIR`. The driver checked inheritance on a nested directory
and file before timing. SQLite 3.54.1 used default ext4 file
settings, WAL/FULL and a 15-second busy timeout. Each variant
ran in nine rotated rounds at three and sixteen clients.
The 54 cases reopened and verified **513,000 exact key/value
pairs**. Process CPU and RSS cover setup through verification.

| Clients | Variant | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA default | 487.87 / 512.24 / 594.02 | 1.44 / 1.94 / 3.20 | 505.21 | 5,938 | 0.065 | 3.55 |
| 3 | EMDA journal | 485.00 / 505.17 / 528.68 | 1.50 / 1.83 / 2.56 | 495.98 | 6,049 | 0.066 | 3.53 |
| 3 | SQLite | 477.67 / 1,192.89 / 1,702.59 | 4.35 / 11.43 / 17.91 | 2,294.08 | 1,308 | 0.124 | 5.11 |
| 16 | EMDA default | 559.98 / 735.63 / 2,401.96 | 1.33 / 6.04 / 33.20 | 576.22 | 27,767 | 0.197 | 7.09 |
| 16 | EMDA journal | 555.70 / 743.74 / 1,584.94 | 1.35 / 16.02 / 34.52 | 565.92 | 28,272 | 0.190 | 7.09 |
| 16 | SQLite | 465.57 / 1,152.52 / 1,968.77 | 4.41 / 9.20 / 15.20 | 10,188.63 | 1,570 | 0.550 | 10.09 |

Against default EMDA, the journal variant changed median paired
write p50 by −5.61 µs at three clients (7/9 wins) and −0.96 µs
at sixteen clients (6/9). Paired p99 changed by −30.78 µs
(8/9 wins) and −50.20 µs (5/9). Median paired completion
improved by 7.47 ms and 0.37 ms, respectively.

SQLite led the journal variant's write p50 by paired medians
of 8.89 µs at three clients and 82.93 µs at sixteen. The
journal variant won 3/9 and 0/9 of those rounds, respectively.
It completed every paired run sooner. Both write-median
targets remain open. These were clean reopen checks on a
temporary ext4 file configuration. The earlier
[nested-filesystem journal experiment](../2026-11-30-kv-ext4-data-journal/README.md)
used a different stack and interruption model. This trial
did not cut power on the native configuration. It provides
no change to engine code or deployment defaults.

[Two-file summary](probe-summary.json) · [Engine summary](embedded-summary.json)
· [Raw samples and replay scripts](raw-results.tar.gz)

# Direct I/O for the independent KV marker alone

The AtlasServer ext4 file fixture keeps the record log buffered
and places the marker in its own inode. Small writes a 36-byte
marker. Buffered-page and direct-page write the whole 4 KiB
marker with each group and call fdatasync for both files.
Buffered-dsync and direct-dsync dispatch the log worker and
then write the marker using O_DSYNC. Both the log worker and
marker write must finish before the iteration completes.
[Linux open documentation](https://man7.org/linux/man-pages/man2/open.2.html)

Five rotated rounds on CPUs 0–1 used three or sixteen synthetic
records per group and 400 groups per case. All 50 cases verified
190,000 exact records and 50 full marker pages after reopening.
Device counters include setup and unrelated host activity. CPU
and RSS include setup and verification. The fixture measures
file operations with no engine concurrency or power interruption.

| Records/group | Marker mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | Peak RSS (MiB) | Flushes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | small | 433.99 / 558.01 / 689.77 | 178.77 | 6,712 | 29.10 | 1.71 | 804 |
| 3 | buffered-page | 441.58 / 551.26 / 626.40 | 183.72 | 6,532 | 31.17 | 1.71 | 804 |
| 3 | direct-page | 522.89 / 686.91 / 815.86 | 217.86 | 5,508 | 36.35 | 1.58 | 804 |
| 3 | buffered-dsync | 450.96 / 581.01 / 671.84 | 187.38 | 6,404 | 30.73 | 1.64 | 804 |
| 3 | direct-dsync | 432.96 / 584.43 / 787.28 | 179.73 | 6,677 | 28.41 | 1.71 | 804 |
| 16 | small | 455.54 / 594.21 / 752.02 | 189.14 | 33,838 | 33.63 | 1.71 | 804 |
| 16 | buffered-page | 473.45 / 758.66 / 1338.20 | 201.05 | 31,833 | 35.01 | 1.64 | 804 |
| 16 | direct-page | 556.81 / 809.31 / 1174.65 | 227.32 | 28,154 | 39.97 | 1.63 | 804 |
| 16 | buffered-dsync | 457.72 / 588.24 / 706.54 | 183.93 | 34,796 | 33.91 | 1.63 | 804 |
| 16 | direct-dsync | 487.73 / 663.49 / 835.99 | 199.48 | 32,083 | 37.10 | 1.54 | 804 |

| Records/group | Marker mode | Reference | p50 wins | p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | buffered-page | small | 2/5 | 4/5 | 2/5 | +16.44 |
| 3 | direct-page | buffered-page | 0/5 | 0/5 | 0/5 | +83.47 |
| 3 | buffered-dsync | buffered-page | 3/5 | 2/5 | 3/5 | -4.10 |
| 3 | buffered-dsync | small | 0/5 | 3/5 | 2/5 | +12.34 |
| 3 | direct-dsync | buffered-dsync | 3/5 | 1/5 | 3/5 | -12.62 |
| 3 | direct-dsync | small | 2/5 | 3/5 | 2/5 | +11.84 |
| 16 | buffered-page | small | 1/5 | 0/5 | 2/5 | +36.96 |
| 16 | direct-page | buffered-page | 1/5 | 3/5 | 1/5 | +81.98 |
| 16 | buffered-dsync | buffered-page | 3/5 | 4/5 | 4/5 | -5.47 |
| 16 | buffered-dsync | small | 2/5 | 2/5 | 2/5 | +13.84 |
| 16 | direct-dsync | buffered-dsync | 0/5 | 1/5 | 0/5 | +9.27 |
| 16 | direct-dsync | small | 0/5 | 2/5 | 1/5 | +31.77 |

Direct-page raised the paired sixteen-record median by 81.98 µs
relative to buffered-page. Direct-dsync lost every sixteen-record
paired median and completion window relative to buffered-dsync.
All modes recorded a median 804 block-layer flush completions
per case. These results leave the original buffered marker path
in place.

[Summary](summary.json) · [Raw results and source](raw-results.tar.gz)

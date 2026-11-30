# Filesystem-scoped sync with an independent KV marker

A private ARM64 Lima guest ran this file diagnostic on disposable
32 MiB ext4 loop volumes with direct-I/O backing. Each case
writes synthetic 112-byte records to one file and a fixed 36-byte
marker to a separate inode. After both writes return, it either
syncs the two files in parallel, syncs those descriptors in sequence,
or calls `syncfs` on the isolated filesystem. Sequential ordering
in this diagnostic is the order of the two sync calls. It does not
change when the writes occur.

The `syncfs` file descriptor refers only to the disposable volume.
Linux waits for the filesystem's I/O, and reports filesystem-level
errors. This is not a per-database primitive on a shared mount.
[Linux syncfs documentation](https://man7.org/linux/man-pages/man2/syncfs.2.html)

Each data mode ran five rotated rounds at three and sixteen
records per group. The 60 cases verified 228,000 exact records
and 60 final markers after close and reopen. CPU and RSS include
setup and verification. These are file-level measurements on
nested guest storage with no engine scheduling or fault injection.

| ext4 mode | Records/group | Policy | p50 / p95 / p99 (µs) | Window (ms) | Groups/s | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| ordered | 3 | parallel | 126.25 / 324.67 / 386.71 | 62.19 | 6,432 | 8.91 | 2.50 |
| ordered | 3 | syncfs | 117.83 / 576.92 / 735.62 | 82.36 | 4,857 | 6.59 | 2.50 |
| ordered | 3 | ordered | 149.88 / 360.21 / 429.04 | 73.05 | 5,476 | 7.62 | 2.50 |
| ordered | 16 | parallel | 124.46 / 327.62 / 394.29 | 59.87 | 6,681 | 9.54 | 2.50 |
| ordered | 16 | syncfs | 114.04 / 564.54 / 710.12 | 77.75 | 5,145 | 7.82 | 2.50 |
| ordered | 16 | ordered | 146.79 / 363.08 / 428.00 | 69.13 | 5,787 | 8.72 | 2.50 |
| journal | 3 | parallel | 271.58 / 744.21 / 944.21 | 128.38 | 3,116 | 11.85 | 2.50 |
| journal | 3 | syncfs | 346.33 / 883.62 / 1084.25 | 159.72 | 2,504 | 8.74 | 2.50 |
| journal | 3 | ordered | 273.67 / 493.33 / 556.29 | 126.77 | 3,155 | 8.54 | 2.50 |
| journal | 16 | parallel | 268.67 / 371.79 / 391.71 | 117.59 | 3,402 | 13.67 | 2.50 |
| journal | 16 | syncfs | 341.58 / 440.75 / 466.67 | 146.56 | 2,729 | 10.41 | 2.50 |
| journal | 16 | ordered | 288.79 / 401.92 / 424.04 | 128.17 | 3,121 | 10.91 | 2.50 |

In ext4 ordered mode, the filesystem sync lowered the sixteen-record
p50 from 124.46 to 114.04 µs and raised p99 from 394.29 to 710.12 µs.
The total window increased from 59.87 to 77.75 ms. In journal mode,
filesystem sync raised both medians and the window. The evidence
favors retaining the independent file-specific sync path. These
measurements are separate from the matched native Pi benchmark.

[Summary and paired differences](summary.json) · [Raw results and source](raw-results.tar.gz)

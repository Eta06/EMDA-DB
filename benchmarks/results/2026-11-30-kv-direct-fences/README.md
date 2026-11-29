# Direct writes with two independent durable syncs

This file-level diagnostic ran on the AtlasServer x86-64 VM with
ext4 on virtio storage and CPUs 0–1. Each timed iteration writes
the next data block and updates a fixed boundary block on separate
files in parallel. Both workers call `fdatasync`; the iteration
ends after both calls succeed. The first control writes 1,920 data
bytes and 36 boundary bytes per iteration. All other modes write
aligned 4 KiB blocks on both files, so they isolate the choice of
`O_DIRECT` from the change in write size. Each new file was
initialized and synchronized before timing.

Five rotated rounds verified all 12,000 data blocks and 25 final
boundary blocks byte-for-byte after closing and reopening both
files. Verification used new direct-read descriptors. Process
CPU and RSS include fixture setup and verification. This is a
file diagnostic with no database calls or power cut. Linux direct
I/O can bypass the page cache but requires suitable alignment and
does not itself provide the durability guarantee of a sync.
[Linux open(2)](https://man7.org/linux/man-pages/man2/open.2.html)
and [Linux fsync(2)](https://man7.org/linux/man-pages/man2/fsync.2.html)
document the related conditions.

| Mode | P50 / p95 / p99 (µs) | Window (ms) | Pairs/s | CPU (s) | Peak RSS (MiB) | P50 wins vs aligned control |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| small-buffered | 570.5 / 889.9 / 1247.4 | 285.06 | 1,684 | 0.153 | 19.23 | 1/5 |
| aligned-buffered | 550.3 / 851.3 / 1278.6 | 266.91 | 1,798 | 0.144 | 19.10 | — |
| direct-log | 540.9 / 822.5 / 1242.0 | 253.70 | 1,892 | 0.142 | 19.28 | 4/5 |
| direct-marker | 565.3 / 797.1 / 1038.5 | 296.72 | 1,618 | 0.160 | 19.23 | 2/5 |
| direct-both | 546.6 / 761.8 / 994.3 | 267.64 | 1,793 | 0.141 | 19.25 | 3/5 |

Direct data-file writes improved the median in four of five paired
rounds against the aligned control. The pooled median moved from
550.3 to 540.9 µs. Direct writes on both files had the lowest pooled
p99 (994.3 µs) and a marginally longer completion window than the
aligned buffered control. These VM measurements do not establish
enough latency headroom for an engine layout change. Pi NVMe is
queued for independent verification.

The [summary](summary.json) records the settings and the
[raw archive](raw-results.tar.gz) contains the runner, exact
latency samples and logs. To repeat on an idle Linux host, create
an empty fixture parent on the target filesystem and run
`taskset -c 0,1 python3 run.py matrix fixtures atlas.json`.

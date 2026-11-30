# Paired io_uring data syncs for an independent KV witness

Two synthetic rotations on Pi 5 NVMe ext4 compare paired
worker-thread data syncs with two `io_uring` sync entries, with
and without forced async offload. Record and boundary writes
complete before either sync submission, and both successful
completions are required. The regular modes keep the two files
separate. The same-inode control measures a diagnostic floor
and is outside the independent-witness contract.
[Linux io_uring sync semantics](https://man7.org/linux/man-pages/man2/io_uring_enter.2.html)

Each pass rotates seven rounds at three and sixteen records per
group on CPUs 0–1. A case includes 600 groups of 112-byte records
and a fixed 36-byte marker. The two passes checked 638,400 exact
records and 112 final markers after closing and reopening all files.
The repeat records process CPU and RSS through verification.
Timing covers both positioned writes and sync. No database calls,
crash replay or system-wide syncs are part of this diagnostic.

| Records/group | Mode | p50 / p95 / p99 (µs) | Wall (ms) | Groups/s | CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 3 | parallel | 465.56 / 498.17 / 1707.41 | 284.05 | 2,112 | 21.42 | 0.53 |
| 3 | ring | 882.00 / 2312.91 / 3492.55 | 532.41 | 1,127 | 33.50 | 0.53 |
| 3 | ring-async | 860.52 / 2016.46 / 2290.87 | 521.87 | 1,150 | 24.22 | 0.53 |
| 3 | combined | 450.48 / 1702.74 / 1770.48 | 277.00 | 2,166 | 11.17 | 0.53 |
| 16 | parallel | 469.56 / 486.17 / 491.35 | 285.01 | 2,105 | 23.77 | 0.53 |
| 16 | ring | 866.39 / 893.54 / 910.57 | 520.73 | 1,152 | 27.84 | 0.53 |
| 16 | ring-async | 865.22 / 900.76 / 923.32 | 525.56 | 1,142 | 27.93 | 0.53 |
| 16 | combined | 448.69 / 467.43 / 472.67 | 268.03 | 2,239 | 13.70 | 0.53 |

Neither ring mode improved the two-file median. The repeat's
sixteen-record median was 469.56 µs for the threaded control,
866.39 µs for plain io_uring and 865.22 µs with forced async.
This extends the [earlier narrower-stride diagnostic](../2026-11-29-kv-collection-wake/README.md)
to groups containing three or sixteen records and leaves the
threaded path in use.

[Summary](summary.json) · [Raw samples and source](raw-results.tar.gz)

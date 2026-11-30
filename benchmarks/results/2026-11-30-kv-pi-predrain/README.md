# Start writeback before the two durable KV syncs

The Pi 5 file probe wrote fixed-size synthetic records on NVMe
ext4 and updated a marker in another inode. Parallel mode
started both fdatasync calls after the writes. Hint first
submitted writeback on both file ranges. Predrain additionally
waited for that writeback before starting the two fdatasync calls.
Every mode waited for both fdatasync calls before ending a group.
[Linux sync_file_range documentation](https://man7.org/linux/man-pages/man2/sync_file_range.2.html)

The process ran on CPUs 0–1, rotating six rounds at three and
sixteen records per group. Each case wrote 400 groups and checked
every record and the final marker after reopening both files.
All 36 markers and 136,800 records matched exactly. The CPU and
peak RSS cover setup through verification. NVMe stats describe
the entire device during the case, including setup and any
unrelated activity. This is a file-level diagnostic.

| Records/group | Mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | Peak RSS (MiB) | Flushes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | parallel | 457.83 / 474.43 / 486.37 | 184.62 | 6,500 | 13.22 | 0.53 | 802 |
| 3 | hint | 452.74 / 475.69 / 499.76 | 183.03 | 6,556 | 11.28 | 0.53 | 802 |
| 3 | predrain | 470.65 / 488.69 / 500.11 | 189.93 | 6,318 | 13.22 | 0.53 | 802 |
| 16 | parallel | 471.06 / 502.33 / 697.54 | 188.66 | 33,923 | 16.05 | 0.53 | 802 |
| 16 | hint | 462.22 / 537.24 / 879.32 | 187.69 | 34,099 | 14.01 | 0.53 | 802 |
| 16 | predrain | 474.63 / 550.63 / 592.39 | 191.78 | 33,371 | 15.93 | 0.53 | 802 |

| Records/group | Against parallel | p50 wins | p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | hint | 4/6 | 3/6 | 5/6 | -7.84 |
| 3 | predrain | 0/6 | 0/6 | 1/6 | +15.00 |
| 16 | hint | 5/6 | 3/6 | 4/6 | -9.94 |
| 16 | predrain | 1/6 | 1/6 | 1/6 | +7.28 |

Async hints lowered the median in five of six paired
sixteen-record rounds and increased pooled p99. Waiting for
writeback increased the paired median at both group sizes.
All modes had a median 802 completed NVMe flushes per case.
This result supports testing asynchronous dispatch in the
database commit path. The probe establishes clean reopen and
does not exercise database isolation or interruption recovery.

[Summary](summary.json) · [Raw samples and source](raw-results.tar.gz)

# Mapped writes to the independent KV boundary on Pi 5

This file-level probe keeps initialized log and commit-boundary
files on separate inodes on Pi 5 NVMe ext4. All modes write the same
records to the log and wait for its worker's fdatasync. The control
updates the 36-byte boundary with pwrite and waits for fdatasync.
The other modes update that boundary through a shared mapping and
wait for fdatasync on the file or MS_SYNC on the mapping. The
timer ends after both operations report success.

Nine rotated rounds at each group size ran on CPUs 0–1 with
1,000 iterations per case. Across 54 cases the fixture verified
**513,000 log records and 54 final boundary values** byte-for-byte
after closing and reopening both files. CPU and RSS include setup
and verification. The device flush counter includes fixture setup
and any concurrent device activity.

| Records per group | Mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | RSS (KiB) | Flushes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | pwrite and fdatasync | 468.65 / 544.85 / 649.22 | 476.21 | 6,300 | 32.68 | 544 | 2,002 |
| 3 | mapped and fdatasync | 460.07 / 484.41 / 533.00 | 468.78 | 6,400 | 33.92 | 544 | 2,002 |
| 3 | mapped and msync | 470.02 / 569.82 / 671.74 | 484.84 | 6,188 | 34.76 | 544 | 2,002 |
| 16 | pwrite and fdatasync | 469.15 / 517.46 / 578.43 | 477.77 | 33,489 | 39.01 | 544 | 2,002 |
| 16 | mapped and fdatasync | 468.80 / 520.24 / 594.98 | 475.99 | 33,614 | 40.28 | 544 | 2,002 |
| 16 | mapped and msync | 470.98 / 488.89 / 509.54 | 481.63 | 33,221 | 40.21 | 544 | 2,002 |

| Records per group | Mode | Paired p50 change (µs) | p50 wins | p99 wins | Completion wins |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | mapped and fdatasync | −7.89 | 8/9 | 8/9 | 8/9 |
| 3 | mapped and msync | +5.15 | 4/9 | 4/9 | 7/9 |
| 16 | mapped and fdatasync | +2.50 | 3/9 | 5/9 | 4/9 |
| 16 | mapped and msync | −2.02 | 5/9 | 6/9 | 5/9 |

Mapping with fdatasync gave a small reproducible gain at three
records with higher CPU. All modes issued a median 2,002 device
flushes, and neither mapping mode showed a consistent
sixteen-record median gain. This probe measures clean reopen
on initialized files. Engine admission, live marker validation,
and fault recovery are outside the fixture. A mapping can also
raise SIGBUS on backing-file truncation, which matters for the
Store's recoverable I/O error contract. The engine keeps its
current write path.

[Verified measurements](summary.json) ·
[Raw timings, source, build log and analyzer](raw-results.tar.gz).

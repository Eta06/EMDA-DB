# Single-file KV synchronization alternatives on Pi 5

This file-level diagnostic rotates six variants on the Pi 5
NVMe ext4 fixture with CPUs 0–1. It writes synthetic fixed
112-byte records and 36-byte markers. Seven rounds at each
of two group sizes ran 700 updates per case. After closing
and reopening every fixture, the runner verified 558,600
records and 19,656 markers byte-for-byte. CPU and RSS cover
setup and verification. The probe does not run the Store or
simulate an interruption.

- Fixed writes the record range and fixed marker range, then calls `fdatasync`.
- Mapped variants update the same ranges through a shared mapping, then call
  `fdatasync` or `msync(MS_SYNC)` on the mapping.
- Xattr stores the marker in a file attribute and calls `fsync`.
- Trailer variants place the marker in the same contiguous write as the
  records. One uses `pwrite` and `fdatasync`. The other uses
  `pwritev2(RWF_DSYNC)`, whose synchronization applies to the written range.
  [Linux pwritev2 documentation](https://man7.org/linux/man-pages/man2/pwritev2.2.html)

| Records/group | Variant | p50 / p95 / p99 (µs) | Groups/s | CPU (ms) | Peak RSS (MiB) | Median paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 3 | fixed | 442.20 / 459.87 / 474.93 | 2,240 | 11.08 | 0.53 | +0.00 |
| 3 | mmap-fdatasync | 520.28 / 541.24 / 576.15 | 1,881 | 12.69 | 1.03 | +79.50 |
| 3 | mmap-msync | 519.41 / 539.41 / 601.07 | 1,889 | 14.48 | 1.03 | +77.90 |
| 3 | xattr-fsync | 1032.98 / 1118.61 / 1153.00 | 953 | 13.15 | 0.53 | +593.39 |
| 3 | trailer-fdatasync | 426.00 / 448.93 / 460.07 | 2,323 | 9.01 | 0.53 | -16.41 |
| 3 | trailer-dsync | 426.83 / 456.76 / 539.31 | 2,313 | 10.02 | 0.53 | -15.06 |
| 16 | fixed | 451.98 / 469.07 / 478.07 | 2,181 | 16.25 | 0.53 | +0.00 |
| 16 | mmap-fdatasync | 522.59 / 568.56 / 585.33 | 1,860 | 18.54 | 2.03 | +72.81 |
| 16 | mmap-msync | 524.74 / 570.13 / 581.32 | 1,868 | 17.89 | 2.03 | +77.73 |
| 16 | xattr-fsync | 1045.35 / 1125.98 / 1181.54 | 948 | 15.45 | 0.53 | +598.83 |
| 16 | trailer-fdatasync | 434.41 / 454.87 / 466.39 | 2,275 | 13.81 | 0.53 | -13.92 |
| 16 | trailer-dsync | 435.65 / 453.91 / 460.70 | 2,286 | 13.79 | 0.53 | -13.21 |

Both mapped variants and xattr raised the median in all seven
rounds at both group sizes. The contiguous trailer variants
improved it in all seven paired rounds at both sizes. The
buffered trailer with `fdatasync` removed about 14 µs at the
median paired difference for sixteen records. The synthetic
trailer layout has no separately verifiable latest boundary.
Removing an entire trailing group together with its trailer
would erase both the records and evidence that the group was
committed. The result measures a faster write layout, with
no engine change or durability equivalence claim.

[Summary and paired values](summary.json) · [Raw samples and source](raw-results.tar.gz)

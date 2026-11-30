# Keep individual durable write groups within filesystem pages

A synthetic file fixture ran on AtlasServer ext4 virtio with
CPUs 0–1. Each group writes 3 or 16 fixed-width records and
updates an independent marker inode. Both file syncs must
complete before the group returns. Three policies use identical
initialized reserves. Dense writes consecutively. Contained pads
only when a group would cross a 4 KiB boundary. Page-slot starts
each group on a fresh page. The fixture checks every record at
its planned location and checks the final marker after reopening.

Six rotated rounds with 600 groups per case verified 205,200
records and 36 markers. CPU and peak RSS cover setup through
verification. The device counters include unrelated I/O and
initialization. The logical span includes padding and does not
describe reserved disk allocation. Group elapsed time includes
both writes and both syncs. This fixture does not impose a
database record format or a production change.

| Records/group | Mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | Peak RSS (MiB) | Logical span (KiB) | Write sectors |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | dense | 462.58 / 615.63 / 873.75 | 294.95 | 6,103 | 50.06 | 1.56 | 196.88 | 14,936 |
| 3 | contained | 438.41 / 581.32 / 697.63 | 269.39 | 6,682 | 47.12 | 1.63 | 199.94 | 14,560 |
| 3 | page-slot | 456.70 / 602.70 / 762.91 | 282.13 | 6,380 | 49.40 | 1.69 | 2,396.33 | 14,560 |
| 16 | dense | 495.57 / 641.81 / 815.47 | 311.91 | 30,778 | 59.74 | 1.63 | 1,050.00 | 16,360 |
| 16 | contained | 466.95 / 608.20 / 743.36 | 292.16 | 32,859 | 53.54 | 1.60 | 1,199.50 | 14,560 |
| 16 | page-slot | 467.34 / 610.48 / 729.51 | 295.23 | 32,517 | 54.49 | 1.57 | 2,397.75 | 14,560 |

| Records/group | Mode vs dense | Write median wins | Completion wins | Median paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: |
| 3 | contained | 4/6 | 4/6 | -20.78 |
| 3 | page-slot | 3/6 | 3/6 | +4.54 |
| 16 | contained | 4/6 | 4/6 | -43.37 |
| 16 | page-slot | 5/6 | 5/6 | -20.65 |

At sixteen records, contained writes avoided 225 page crossings
per case. Pooled p50 fell from 495.57 to 466.95 µs, with four
of six paired median wins. The logical span grew by 14.2% and
the observed device write sectors fell. Page-slot grew the
span by 128.4% and had similar pooled latency. Both retained
a median 1,204 flushes per case. This is evidence about file
placement on Atlas. The native Pi comparison is separate.

[Summary](summary.json) · [Raw results and source](raw-results.tar.gz)

# Borrowing one SQL column for several accumulators

An ungrouped SQL query whose accumulators all read a single column
now decodes that column once per matched row. It lends the value to
accumulators in plan order. The existing row and schema checks, null
handling, distinct-value caps, and accumulator behavior still apply.
The targeted shape is `SELECT MIN(val), MAX(val), SUM(val) FROM events`.
The other three queries serve as controls for filters, grouping and joins.

The first candidate cached the previous column in all aggregate loops.
It improved the scan and raised grouped-query medians by 2–3% on macOS.
The final candidate recognizes the shared-column shape once per query.
Grouped queries still use the original loop. The raw archive retains
both patches and the first macOS comparison.

The fixture used 15,000 and 50,000 rows, with 30 timed executions per
query after one verified execution. The baseline was `0bf9e783`.
Whole-process CPU and peak RSS include seeding, both stores and cleanup.
Times are pooled median / p95 in milliseconds, baseline → candidate.

## macOS 27.0, Apple M6 and APFS

Six alternating pairs per fixture.

| Rows | Store | Scan | Filter | Group | Join with grouping |
| ---: | --- | ---: | ---: | ---: | ---: |
| 15,000 | Ordinary | 2.048 / 3.599 → 1.879 / 3.504 | 1.417 / 1.464 → 1.418 / 1.469 | 1.723 / 1.779 → 1.726 / 1.796 | 3.027 / 3.099 → 3.069 / 3.313 |
| 15,000 | Checkpoint | 1.896 / 1.935 → 1.754 / 1.947 | 1.808 / 1.865 → 1.812 / 1.954 | 2.091 / 2.152 → 2.106 / 2.181 | 3.408 / 3.518 → 3.457 / 3.665 |
| 50,000 | Ordinary | 5.121 / 9.882 → 4.666 / 9.350 | 4.767 / 5.025 → 4.768 / 5.017 | 5.820 / 6.063 → 5.776 / 6.025 | 10.113 / 10.421 → 10.155 / 10.479 |
| 50,000 | Checkpoint | 6.339 / 6.561 → 5.936 / 6.622 | 6.135 / 6.325 → 6.156 / 6.916 | 7.018 / 7.268 → 7.026 / 7.763 | 11.405 / 13.362 → 11.422 / 11.779 |

| Rows | CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 608.4 → 602.5 | 15.73 → 15.16 |
| 50,000 | 2,136.9 → 2,103.4 | 34.45 → 32.34 |

The 50,000-row scan median fell 8.9% on ordinary storage and 6.4%
on checkpoint storage. Some control tails increased, including the
checkpoint filter and group queries at 50,000 rows.

## Raspberry Pi 5, Linux 6.12 and NVMe ext4

Four alternating pairs per fixture used CPUs 0–1.

| Rows | Store | Scan | Filter | Group | Join with grouping |
| ---: | --- | ---: | ---: | ---: | ---: |
| 15,000 | Ordinary | 6.710 / 7.111 → 6.143 / 6.413 | 6.541 / 6.882 → 6.515 / 6.876 | 7.397 / 8.895 → 7.394 / 8.138 | 13.525 / 14.182 → 13.714 / 14.700 |
| 15,000 | Checkpoint | 8.225 / 8.615 → 7.715 / 8.358 | 8.009 / 8.248 → 7.915 / 8.279 | 8.750 / 9.022 → 8.641 / 8.893 | 15.030 / 15.676 → 14.962 / 15.807 |
| 50,000 | Ordinary | 22.732 / 23.042 → 21.116 / 22.204 | 22.159 / 22.563 → 22.036 / 22.657 | 24.841 / 26.228 → 24.833 / 25.818 | 45.534 / 47.346 → 45.778 / 46.473 |
| 50,000 | Checkpoint | 27.744 / 28.894 → 26.019 / 27.160 | 27.254 / 27.691 → 27.267 / 28.569 | 29.544 / 30.338 → 29.571 / 31.269 | 50.681 / 52.189 → 50.621 / 52.426 |

| Rows | CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 2,430.8 → 2,404.3 | 10.58 → 10.58 |
| 50,000 | 8,204.6 → 8,131.0 | 21.34 → 20.66 |

The 50,000-row scan medians fell 7.1% on ordinary storage and 6.2%
on checkpoint storage. The checkpoint filter and group controls
had higher p95 latency. The final matrices verified 9,600 timed
results across macOS and Linux.

The [raw archive](raw-results.tar.gz) contains both candidate patches,
binary hashes, platform records, test logs, fixtures and timing samples.

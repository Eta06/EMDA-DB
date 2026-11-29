# Reuse lookup keys when grouping joined rows

Aggregate joins now fill a reusable lookup vector for each joined row.
Its text key cells borrow the already-materialized row. A newly seen
group keeps its own lookup key and copies one representative row key
for the output. Every row still updates the same accumulators in the
same order, with the existing group and distinct-value bounds. Real
keys still treat negative and positive zero as one group.

The 50,000-row fixture produces eight groups. The original grouping
loop built two vectors for each of its 50,000 joined rows. The new
loop uses one reusable vector and two allocations for each new group
in that part of the query. This comparison still materializes joined
rows before grouping.

Release binaries compared `db162754` with the archived candidate
patch. Each run verified four prepared queries on the same seeded
ordinary and checkpoint fixtures, with 30 timed samples per query
after an untimed execution. Reported times are pooled median / p95 in
milliseconds, baseline → candidate. Process CPU and peak RSS cover
setup, both stores, all queries, and cleanup.

## macOS 27.0, Apple M6 and APFS

Six alternating pairs per fixture.

| Rows | Store | Scan | Filter | Group | Join and group |
| ---: | --- | ---: | ---: | ---: | ---: |
| 15,000 | Ordinary | 1.832 / 3.332 → 1.986 / 3.820 | 1.405 / 1.498 → 1.427 / 1.529 | 1.720 / 1.815 → 1.717 / 1.777 | 3.041 / 3.408 → 2.777 / 2.880 |
| 15,000 | Checkpoint | 1.748 / 1.876 → 1.749 / 1.965 | 1.793 / 1.861 → 1.815 / 2.172 | 2.088 / 2.159 → 2.087 / 2.333 | 3.431 / 3.544 → 3.173 / 3.257 |
| 50,000 | Ordinary | 4.704 / 8.508 → 4.729 / 9.523 | 4.761 / 5.005 → 4.812 / 5.043 | 5.819 / 6.189 → 5.775 / 6.019 | 10.239 / 10.554 → 9.269 / 9.672 |
| 50,000 | Checkpoint | 5.948 / 6.157 → 5.914 / 6.140 | 6.182 / 6.389 → 6.156 / 6.496 | 7.043 / 7.305 → 7.004 / 7.383 | 11.501 / 12.070 → 10.523 / 10.892 |

| Rows | CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 598.8 → 595.4 | 15.16 → 15.41 |
| 50,000 | 2,058.0 → 1,997.6 | 32.30 → 32.06 |

The 50,000-row join median fell 9.5% on ordinary storage and 8.5%
on checkpoint storage. The 15,000-row ordinary scan control was slower.

## Raspberry Pi 5, Linux 6.12 and NVMe ext4

Four alternating pairs per fixture used CPUs 0–1.

| Rows | Store | Scan | Filter | Group | Join and group |
| ---: | --- | ---: | ---: | ---: | ---: |
| 15,000 | Ordinary | 6.165 / 6.319 → 6.197 / 6.319 | 6.533 / 6.681 → 6.560 / 6.881 | 7.413 / 7.589 → 7.491 / 7.996 | 13.804 / 14.591 → 12.775 / 13.920 |
| 15,000 | Checkpoint | 7.692 / 8.016 → 7.806 / 8.135 | 8.078 / 8.357 → 8.221 / 8.517 | 8.688 / 8.934 → 8.835 / 9.017 | 15.015 / 15.470 → 14.317 / 14.999 |
| 50,000 | Ordinary | 20.864 / 21.416 → 21.104 / 21.851 | 21.983 / 22.308 → 22.425 / 23.304 | 24.642 / 25.837 → 25.201 / 26.307 | 45.769 / 47.131 → 42.681 / 43.995 |
| 50,000 | Checkpoint | 25.896 / 26.755 → 26.389 / 27.200 | 27.048 / 28.158 → 27.593 / 28.428 | 29.298 / 29.593 → 30.165 / 31.612 | 50.798 / 52.359 → 47.723 / 49.072 |

| Rows | CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 2,417.4 → 2,375.9 | 10.67 → 10.67 |
| 50,000 | 8,103.9 → 8,005.2 | 20.55 → 21.10 |

The 50,000-row join medians fell 6.7% on ordinary storage and 6.1%
on checkpoint storage. Several non-join controls ran slower. Peak
RSS for the full 50,000-row Pi process increased 0.55 MiB.

Across both platforms, 9,600 timed results matched expectations.
The join and subquery suites passed on each, including the
SQLite comparison for grouped inner and outer joins.

The [raw archive](raw-results.tar.gz) includes the source patch,
binary hashes, platform records, fixtures, test logs and timings.

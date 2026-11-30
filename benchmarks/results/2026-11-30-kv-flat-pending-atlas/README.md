# Flat pending-key tracking on Atlas

The prototype uses a reserved flat vector for up to 32 distinct
pending keys. It promotes once to the existing tree if it exceeds
that count. It retains exact duplicate counts, latest presence
and exclusive range endpoints. Published and queued mutations
retain the same isolation rules. The `prior` mode uses the previous
executable. The `tree` and `flat` modes share the same new executable.

Both Atlas rotations used x86-64 ext4, CPUs 0–1 and seven paired
rounds at three and sixteen clients. Each client durably wrote and
immediately read 1,000 distinct keys. Every case verified exact
pairs after reopening, for 1,064,000 total. SQLite 3.54.1 used the
pinned embedded binary, WAL/FULL and a 15-second busy timeout.

The first rotation used the [one-inode diagnostic](../2026-11-30-kv-single-inode-rollback/README.md).
The second reused the exact same executable and kept the independent
marker file and both syncs. Each layout has its own live SQLite
control. The matrices do not provide paired comparisons across layouts.
The candidate passed warnings-denied all-target Clippy and the
promotion, isolation, quota and storage regressions.

## Inline boundary

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 470.41 / 707.16 / 1130.43 | 3.56 / 7.51 / 17.97 | 472.78 | 6,345 | 0.133 | 4.11 |
| 3 | tree | 480.24 / 669.01 / 1093.51 | 3.81 / 7.25 / 16.75 | 531.88 | 5,640 | 0.146 | 4.04 |
| 3 | flat | 457.60 / 630.48 / 954.90 | 3.59 / 7.03 / 16.30 | 483.46 | 6,205 | 0.143 | 4.04 |
| 3 | sqlite | 497.28 / 1604.84 / 2772.57 | 9.09 / 19.44 / 34.76 | 2,140.67 | 1,401 | 0.273 | 5.61 |
| 16 | prior | 621.88 / 1254.05 / 1624.87 | 1.66 / 6.81 / 27.05 | 702.26 | 22,783 | 0.389 | 7.95 |
| 16 | tree | 609.80 / 1242.53 / 1579.02 | 1.53 / 6.40 / 24.33 | 702.39 | 22,779 | 0.363 | 8.00 |
| 16 | flat | 621.04 / 1247.58 / 1565.67 | 1.64 / 6.62 / 24.53 | 700.50 | 22,841 | 0.373 | 8.02 |
| 16 | sqlite | 433.68 / 1299.75 / 2091.58 | 8.95 / 15.08 / 32.87 | 9,703.59 | 1,649 | 1.437 | 10.78 |

| Clients | Flat against | Write p50 wins | Write p99 wins | Completion wins | Median paired write p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 4/7 | 4/7 | 6/7 | -7.16 |
| 3 | tree | 4/7 | 5/7 | 4/7 | -12.56 |
| 3 | sqlite | 4/7 | 7/7 | 7/7 | -9.67 |
| 16 | prior | 3/7 | 5/7 | 3/7 | +16.71 |
| 16 | tree | 3/7 | 3/7 | 4/7 | +3.08 |
| 16 | sqlite | 0/7 | 6/7 | 7/7 | +189.37 |

## Independent boundary

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | prior | 603.04 / 825.69 / 1329.19 | 3.81 / 8.48 / 17.21 | 624.90 | 4,801 | 0.168 | 4.11 |
| 3 | tree | 600.25 / 825.85 / 1476.89 | 3.98 / 8.45 / 17.08 | 624.17 | 4,806 | 0.168 | 4.12 |
| 3 | flat | 592.14 / 777.55 / 1069.05 | 3.82 / 7.92 / 14.32 | 629.62 | 4,765 | 0.162 | 4.15 |
| 3 | sqlite | 448.43 / 1278.67 / 1707.95 | 8.55 / 14.31 / 29.52 | 2,127.08 | 1,410 | 0.271 | 5.64 |
| 16 | prior | 743.65 / 1537.91 / 2021.18 | 1.61 / 6.66 / 22.11 | 855.91 | 18,694 | 0.417 | 8.02 |
| 16 | tree | 803.44 / 1800.05 / 2621.84 | 1.74 / 7.60 / 26.13 | 869.52 | 18,401 | 0.425 | 8.08 |
| 16 | flat | 759.13 / 1605.89 / 2159.53 | 1.61 / 7.14 / 24.40 | 876.19 | 18,261 | 0.419 | 8.06 |
| 16 | sqlite | 421.04 / 1213.00 / 1861.39 | 8.76 / 14.07 / 30.78 | 9,235.03 | 1,733 | 1.383 | 10.78 |

| Clients | Flat against | Write p50 wins | Write p99 wins | Completion wins | Median paired write p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | prior | 5/7 | 7/7 | 5/7 | -20.69 |
| 3 | tree | 5/7 | 7/7 | 5/7 | -6.53 |
| 3 | sqlite | 0/7 | 7/7 | 7/7 | +154.51 |
| 16 | prior | 3/7 | 2/7 | 3/7 | +12.88 |
| 16 | tree | 6/7 | 5/7 | 5/7 | -56.75 |
| 16 | sqlite | 0/7 | 4/7 | 7/7 | +329.94 |

With the independent witness at three clients, the flat vector
lowered write p99 in all seven paired rounds against both EMDA
controls, and lowered their write medians in five. Its pooled p99
was 1.069 ms versus 1.329 ms for the prior binary. At sixteen
clients, the flat variant improved against the same-binary tree
and was slower than the prior executable at pooled p50 and p99.
SQLite led the independent layout's write median in all paired
rounds at both client counts. The result calls for independent
confirmation of the three-client tail improvement on native NVMe
before engine adoption.

[Summary and paired differences](summary.json) · [Raw results and source](raw-results.tar.gz)

# Stream joined rows into SQL aggregation

The join executor lends each projected row directly to grouping. An
aggregate join can now discard that projection after the accumulators
have consumed it. Grouping keeps the owned representative keys and
accumulators it needs for the result. It checks candidate keys exactly
after hashing, including text, NULL and signed zero.

The same input-row cap and visited-row accounting apply. Grouping errors
are reported after the join finishes and its order targets are checked,
preserving the previous precedence for joined-row bounds and integrity
failures. The focused test checks an exact row cap, a group cap failure,
and a larger join whose row-cap error takes precedence. The executor
still keeps required join inputs and groups. Derived inputs can still
be materialized.

The release comparison uses `57ebd3c4` as baseline and the archived
patch as candidate. Each run verifies four prepared queries on ordinary
and checkpoint storage at 15,000 and 50,000 rows. Each query has 30 timed
samples after one untimed execution. The table reports pooled p50/p95
in milliseconds. CPU and peak RSS cover the full benchmark process,
including initialization and both stores.

## macOS 27.0, Apple M6 and APFS

Six alternating pairs per fixture.

| Rows | Store | Scan | Filter | Group | Join and group |
| ---: | --- | ---: | ---: | ---: | ---: |
| 15,000 | Ordinary | 1.865 / 3.245 → 1.932 / 3.610 | 1.424 / 1.518 → 1.408 / 1.539 | 1.725 / 1.796 → 1.720 / 1.832 | 2.783 / 2.997 → 2.684 / 2.858 |
| 15,000 | Checkpoint | 1.753 / 2.002 → 1.745 / 1.875 | 1.817 / 1.905 → 1.805 / 1.866 | 2.084 / 2.183 → 2.084 / 2.206 | 3.199 / 3.412 → 3.062 / 3.236 |
| 50,000 | Ordinary | 4.747 / 8.518 → 4.691 / 8.659 | 4.828 / 5.088 → 4.780 / 5.024 | 5.789 / 6.023 → 5.809 / 6.137 | 9.342 / 9.716 → 8.902 / 9.217 |
| 50,000 | Checkpoint | 5.905 / 6.114 → 5.902 / 6.135 | 6.142 / 6.353 → 6.145 / 6.403 | 6.989 / 7.228 → 7.033 / 7.274 | 10.583 / 10.916 → 10.158 / 10.404 |

| Rows | CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 586.1 → 576.7 | 15.39 → 14.88 |
| 50,000 | 1,975.2 → 1,973.6 | 34.08 → 32.05 |

The 50,000-row process used 2.03 MiB less peak RSS. The ordinary
join-and-group median fell 4.7% and the checkpoint median fell 4.0%.
The 15,000-row ordinary scan control had higher median and p95 latency.

## Raspberry Pi 5, Linux 6.12 and NVMe ext4

Four alternating pairs per fixture used CPUs 0–1.

| Rows | Store | Scan | Filter | Group | Join and group |
| ---: | --- | ---: | ---: | ---: | ---: |
| 15,000 | Ordinary | 6.271 / 6.528 → 6.454 / 6.685 | 6.659 / 6.902 → 6.950 / 7.125 | 7.494 / 7.857 → 7.578 / 7.881 | 12.605 / 12.932 → 11.889 / 12.063 |
| 15,000 | Checkpoint | 7.736 / 8.189 → 7.803 / 8.221 | 8.037 / 8.282 → 8.107 / 8.443 | 8.888 / 9.087 → 8.868 / 9.187 | 14.248 / 15.262 → 13.401 / 14.304 |
| 50,000 | Ordinary | 21.113 / 21.456 → 22.089 / 23.360 | 22.325 / 22.782 → 23.426 / 24.265 | 25.540 / 27.319 → 25.978 / 26.860 | 43.590 / 45.809 → 39.456 / 40.269 |
| 50,000 | Checkpoint | 26.398 / 27.282 → 27.541 / 28.529 | 27.407 / 27.788 → 28.740 / 30.740 | 30.004 / 31.244 → 31.095 / 32.703 | 48.638 / 50.507 → 45.374 / 46.260 |

| Rows | CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 2,373.2 → 2,336.4 | 10.62 → 10.62 |
| 50,000 | 8,042.0 → 7,989.2 | 21.23 → 19.59 |

The 50,000-row process used 1.64 MiB less peak RSS. The ordinary
join-and-group median fell 9.5% and the checkpoint median fell 6.7%.
The unrelated scan, filter and group medians rose by up to 5.0%
on the 50,000-row Pi fixture. Full-process CPU was similar.

Across both platforms, the benchmark verified 9,600 timed results.
The [raw archive](raw-results.tar.gz) includes the exact patch,
build hashes, platform information, manifests, samples, and test logs.

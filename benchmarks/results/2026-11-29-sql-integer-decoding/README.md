# Single-pass short integer decoding in stored rows

A macOS stack sample of the 50,000-row analytical fixture found compact
row parsing among the sampled scan costs. Short JSON integers previously
went through digit recognition followed by a second pass to build the
value. The candidate accumulates the first 18 digits during recognition.
It keeps signed zero and uses the existing wide-integer, decimal and
exponent paths. JSON grammar, schema validation and checked storage
reads still apply.

The benchmark compared release binaries from `278217d5` and the
archived candidate patch. Each run seeded private ordinary and
checkpoint fixtures, used 15,000 or 50,000 rows, then verified every
response to four prepared analytical queries. The workloads were a
plain aggregate, filtered aggregate, grouped aggregate and join with
grouping. Each query ran once before collecting 30 timed samples.
Both storage modes completed the 50,000-row fixture in these runs.

Times below are pooled medians in milliseconds, with p95 in parentheses.
CPU and peak RSS cover both storage modes, including setup and teardown.

## macOS 27.0, Apple M6 and APFS

Six paired rounds per fixture alternated the execution order.

| Rows | Store | Scan | Filter | Group | Join with grouping |
| ---: | --- | ---: | ---: | ---: | ---: |
| 15,000 | Ordinary | 1.928 (3.522) → 2.044 (3.605) | 1.474 (1.526) → 1.409 (1.470) | 1.773 (1.828) → 1.717 (1.780) | 3.036 (3.170) → 3.029 (3.219) |
| 15,000 | Checkpoint | 1.935 (2.003) → 1.882 (1.973) | 1.865 (1.918) → 1.813 (1.863) | 2.144 (2.201) → 2.083 (2.146) | 3.432 (3.548) → 3.405 (3.557) |
| 50,000 | Ordinary | 5.343 (10.139) → 5.153 (10.249) | 4.983 (5.417) → 4.766 (5.003) | 5.961 (6.180) → 5.757 (5.981) | 10.226 (10.520) → 10.136 (10.434) |
| 50,000 | Checkpoint | 6.544 (7.036) → 6.356 (6.596) | 6.300 (6.507) → 6.129 (6.349) | 7.201 (7.420) → 6.984 (7.186) | 11.502 (11.936) → 11.404 (11.728) |

| Rows | Process CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 615.2 → 610.6 | 15.83 → 15.84 |
| 50,000 | 2,176.7 → 2,128.6 | 34.59 → 34.55 |

The ordinary 15,000-row plain scan was slower when it ran first. An
additional eight pairs moved it to the end of the query sequence. The
ordinary median was then 1.576 → 1.542 ms and p95 was 1.665 → 1.735 ms.
That control separates query order from the original comparison. The
archive retains both sets of samples and their workloads.

## Raspberry Pi 5, Linux 6.12 and NVMe ext4

Five pairs per fixture used CPUs 0–1. All 16 latency medians fell.
Some checkpoint p95 values rose, including the 50,000-row filter and
group queries.

| Rows | Store | Scan | Filter | Group | Join with grouping |
| ---: | --- | ---: | ---: | ---: | ---: |
| 15,000 | Ordinary | 7.048 (7.419) → 6.859 (7.211) | 6.875 (7.222) → 6.563 (6.769) | 7.719 (7.986) → 7.503 (7.735) | 13.842 (14.808) → 13.651 (14.045) |
| 15,000 | Checkpoint | 8.463 (8.911) → 8.270 (8.960) | 8.272 (8.840) → 8.132 (8.803) | 8.987 (10.095) → 8.852 (9.280) | 15.531 (16.346) → 15.210 (16.591) |
| 50,000 | Ordinary | 23.816 (24.120) → 23.262 (23.719) | 23.237 (23.692) → 22.405 (23.614) | 26.092 (27.142) → 25.483 (25.898) | 47.069 (49.287) → 46.301 (47.187) |
| 50,000 | Checkpoint | 28.728 (29.289) → 28.201 (29.336) | 28.132 (28.564) → 27.421 (29.067) | 30.390 (31.055) → 29.775 (31.886) | 51.817 (54.639) → 50.991 (51.681) |

| Rows | Process CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 2,522.0 → 2,476.9 | 10.59 → 10.59 |
| 50,000 | 8,502.3 → 8,346.0 | 20.53 → 20.53 |

All runs verified 14,400 timed query results. This workload measures
queries after fixture setup and an untimed execution. The separate
[analytical comparison](../2026-11-29-pgrust-analytical/README.md)
provides PostgreSQL and pgrust measurements from earlier matched fixtures.

The [raw archive](raw-results.tar.gz) includes the exact source patch,
baseline profile, executable hashes, manifests, samples, measurement
scripts and test logs.

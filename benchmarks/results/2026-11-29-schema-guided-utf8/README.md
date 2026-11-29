# UTF-8 validation in schema-guided SQL scans

The schema-guided SQL reader checks complete encoded field names against its
layout and validates UTF-8 when converting value slices to text. The generic
document reader still validates the whole input before parsing. That distinction
preserves the generic path after the [shared-parser experiment](../2026-11-29-flat-utf8-scan/README.md)
lost throughput in the three-client document control.

Median process CPU fell 2.9% on macOS and 6.4% on the Pi, with less than
0.1 MiB change in median peak RSS on each host. Scan, filter, and group
medians fell 7.1–13.1%. Join-and-group medians fell 0.7–1.9%.

| Analytical resource | Baseline | Candidate |
| --- | ---: | ---: |
| macOS CPU time | 2.048 s | 1.988 s |
| macOS peak RSS | 32.44 MiB | 32.42 MiB |
| Pi CPU time | 15.445 s | 14.450 s |
| Pi peak RSS | 20.67 MiB | 20.58 MiB |

Each host ran three alternating baseline/candidate pairs with 50,000 event
rows and 64 lookup rows per store. Each process verified 30 samples per query
and cache condition, for 4,320 timed analytical results. The Pi ran on
CPUs 0–1 with Linux 6.12 and ext4 on NVMe. Each reported Pi cold query read from
storage and its warm counterpart read zero bytes from storage. The macOS run
covered warm queries. Process CPU and peak RSS include fixture setup and
verification.

The ordinary-store document control exercised three Pi clients with 300
durable indexed replacements per client and nine checked lookups per
replacement, for 54,000 operations over both variants. Every run verified 500
documents after reopening. The control measured no throughput regression.
The SQL-specific change does not explain the observed document improvement.

| Pi document control | Baseline | Candidate |
| --- | ---: | ---: |
| Throughput | 14,394 ops/s | 15,843 ops/s |
| Lookup p50 | 8.85 µs | 8.63 µs |
| Lookup p95 | 19.15 µs | 15.39 µs |
| CPU time | 154.1 ms | 135.2 ms |
| Peak RSS | 9.33 MiB | 9.33 MiB |

| Host | Store | Cache | Query | Baseline p50 (ms) | Candidate p50 (ms) | Change |
| --- | --- | --- | --- | ---: | ---: | ---: |
| mac | ordinary | warm | scan | 4.792 | 4.176 | -12.9% |
| mac | ordinary | warm | filter | 4.875 | 4.422 | -9.3% |
| mac | ordinary | warm | group | 5.801 | 5.311 | -8.4% |
| mac | ordinary | warm | join_group | 8.837 | 8.777 | -0.7% |
| mac | checkpoint | warm | scan | 5.899 | 5.395 | -8.5% |
| mac | checkpoint | warm | filter | 6.117 | 5.634 | -7.9% |
| mac | checkpoint | warm | group | 7.057 | 6.556 | -7.1% |
| mac | checkpoint | warm | join_group | 10.188 | 10.107 | -0.8% |
| pi | ordinary | cold | scan | 22.296 | 19.858 | -10.9% |
| pi | ordinary | cold | filter | 23.537 | 21.020 | -10.7% |
| pi | ordinary | cold | group | 27.376 | 23.846 | -12.9% |
| pi | ordinary | cold | join_group | 40.641 | 39.882 | -1.9% |
| pi | ordinary | warm | scan | 21.175 | 18.755 | -11.4% |
| pi | ordinary | warm | filter | 22.331 | 19.948 | -10.7% |
| pi | ordinary | warm | group | 26.115 | 22.699 | -13.1% |
| pi | ordinary | warm | join_group | 39.649 | 39.088 | -1.4% |
| pi | checkpoint | cold | scan | 28.177 | 25.756 | -8.6% |
| pi | checkpoint | cold | filter | 29.466 | 26.831 | -8.9% |
| pi | checkpoint | cold | group | 31.332 | 28.895 | -7.8% |
| pi | checkpoint | cold | join_group | 46.791 | 45.914 | -1.9% |
| pi | checkpoint | warm | scan | 27.211 | 24.741 | -9.1% |
| pi | checkpoint | warm | filter | 28.443 | 25.779 | -9.4% |
| pi | checkpoint | warm | group | 30.277 | 27.902 | -7.8% |
| pi | checkpoint | warm | join_group | 45.802 | 44.985 | -1.8% |

The candidate uses source at `1b197511` plus the archived patch. The
analytical baseline binaries came from the [cold SQLite fixture](../2026-11-29-sql-cold-sqlite/README.md)
with engine source `21087ffb`. The document baseline came from the
[read-heavy document matrix](../2026-11-29-read-heavy-document-matrix/README.md)
with engine source `45f934f2`. Both archived fixture patches match the current
benchmark sources. The intervening engine source change is in an optional
encrypted-backup module absent from these builds.

All 49 targeted macOS tests passed, including Unicode input validation,
streaming recovery, SQL aggregates and joins, and the SQLite oracle.
Formatting and warnings-denied Clippy passed for the library and analytical
example.

[Raw evidence](raw-results.tar.gz) contains the trials, fixture, scripts,
compiler logs, binary hashes, and exact candidate patch. Run
`python3 summarize.py .` from the extracted directory to regenerate the
latency table and process resource summaries.

# Packed integer SQL primary keys

The encoder spreads eight integer nibbles into separate bytes, then converts
each to lowercase hexadecimal with the same addition. It still emits the
ordered `i:<16 hex>` identifier, including the sign-bit transformation. The
test checks every digit in every position against formatted hexadecimal.

| Host | Key sequence | Baseline (ns/key) | Candidate (ns/key) |
| --- | --- | ---: | ---: |
| macOS | Ascending | 2.39 | 1.18 |
| macOS | Spread across the signed range | 2.28 | 1.13 |
| Raspberry Pi | Ascending | 8.48 | 6.08 |
| Raspberry Pi | Spread across the signed range | 8.54 | 6.15 |

The standalone probe builds the two exact implementations from source and
alternates their order over eight pairs per sequence. Each sample encodes
three million integers with compiler barriers on the input and output.

| Analytical process | Baseline | Candidate |
| --- | ---: | ---: |
| macOS CPU time | 1.934 s | 1.919 s |
| macOS peak RSS | 32.31 MiB | 32.36 MiB |
| Pi CPU time | 14.510 s | 14.343 s |
| Pi peak RSS | 20.17 MiB | 20.20 MiB |

Analytical measurements used three alternating pairs per host, 50,000 events
and 64 lookup rows per store. Each process checked 30 samples per query and
temperature. Cold checks ran on the Pi's ext4 NVMe filesystem with CPUs 0–1.
The summary verifies positive storage reads for every cold query and zero
storage reads for its warm control. Process totals include seed and checks.

| Host | Store | Cache | Query | Baseline p50 (ms) | Candidate p50 (ms) | Change |
| --- | --- | --- | --- | ---: | ---: | ---: |
| mac | ordinary | warm | scan | 4.124 | 4.117 | -0.2% |
| mac | ordinary | warm | filter | 4.378 | 4.268 | -2.5% |
| mac | ordinary | warm | group | 5.208 | 5.115 | -1.8% |
| mac | ordinary | warm | join_group | 8.810 | 8.788 | -0.3% |
| mac | checkpoint | warm | scan | 5.374 | 5.305 | -1.3% |
| mac | checkpoint | warm | filter | 5.615 | 5.536 | -1.4% |
| mac | checkpoint | warm | group | 6.528 | 6.341 | -2.9% |
| mac | checkpoint | warm | join_group | 10.041 | 10.033 | -0.1% |
| pi | ordinary | cold | scan | 20.155 | 19.732 | -2.1% |
| pi | ordinary | cold | filter | 21.253 | 20.990 | -1.2% |
| pi | ordinary | cold | group | 23.659 | 23.552 | -0.5% |
| pi | ordinary | cold | join_group | 40.176 | 39.756 | -1.0% |
| pi | ordinary | warm | scan | 19.019 | 18.685 | -1.8% |
| pi | ordinary | warm | filter | 20.074 | 19.796 | -1.4% |
| pi | ordinary | warm | group | 22.514 | 22.398 | -0.5% |
| pi | ordinary | warm | join_group | 39.245 | 38.942 | -0.8% |
| pi | checkpoint | cold | scan | 25.757 | 25.490 | -1.0% |
| pi | checkpoint | cold | filter | 26.798 | 26.451 | -1.3% |
| pi | checkpoint | cold | group | 29.037 | 29.085 | +0.2% |
| pi | checkpoint | cold | join_group | 46.020 | 46.038 | +0.0% |
| pi | checkpoint | warm | scan | 24.772 | 24.425 | -1.4% |
| pi | checkpoint | warm | filter | 25.746 | 25.479 | -1.0% |
| pi | checkpoint | warm | group | 28.008 | 28.159 | +0.5% |
| pi | checkpoint | warm | join_group | 45.020 | 45.053 | +0.1% |

## Point reads and durable writes on macOS

Prepared point reads checked 327,680 timed results with 4,096 seeded rows
per run. The flat and escaped fields exercise both row decoders. All point
medians were within about 2.2%, and the four measured p95 values fell.

| Store | Shape | Baseline p50 / p95 (µs) | Candidate p50 / p95 (µs) |
| --- | --- | ---: | ---: |
| checkpoint | escaped | 1.96 / 2.17 | 1.96 / 2.04 |
| checkpoint | flat | 1.75 / 1.92 | 1.75 / 1.88 |
| ordinary | escaped | 1.92 / 2.46 | 1.96 / 2.42 |
| ordinary | flat | 2.17 / 3.54 | 2.21 / 3.50 |

The write fixture compared witnessed EMDA commits and SQLite 3.49.1 in WAL
mode with `synchronous=FULL` and macOS full sync. Five rotated rounds per
shape used a fresh database per engine and reopened all 120,060 committed
rows for verification. Values below give request p50 / p95 in milliseconds.
The write window covers all client requests together.

| Clients | Requests/client | Rows/request | EMDA baseline p50 / p95 | EMDA candidate p50 / p95 | SQLite p50 / p95 | Write window (ms), baseline / candidate / SQLite |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 1 | 3.366 / 3.938 | 4.782 / 4.907 | 3.544 / 4.019 | 3.43 / 4.83 / 3.63 |
| 1 | 1000 | 1 | 3.961 / 4.057 | 3.964 / 4.056 | 3.762 / 4.035 | 3736.92 / 3617.85 / 3415.53 |
| 1 | 1 | 1000 | 6.172 / 7.099 | 7.044 / 7.197 | 2.814 / 3.919 | 6.21 / 7.09 / 2.86 |
| 3 | 1 | 1 | 7.742 / 7.949 | 5.757 / 7.872 | 7.529 / 15.549 | 7.84 / 6.80 / 15.57 |
| 3 | 1000 | 1 | 6.999 / 8.034 | 6.983 / 8.028 | 3.089 / 4.039 | 7008.75 / 7060.69 / 9389.61 |
| 3 | 1 | 1000 | 14.095 / 20.061 | 11.178 / 18.035 | 5.554 / 16.656 | 14.17 / 12.67 / 14.82 |

Three clients submitting 1,000 separate commits each finished in 7.06 s on
the candidate and 9.39 s on SQLite. SQLite had the lower request median
and p95 for that workload. The one-client 1,000-row batch completed faster
on SQLite. The candidate's one-client batch median was higher than the
baseline in this sample.

The first five one-client, one-row runs had a higher candidate median.
A follow-up with 24 standalone pairs alternating EMDA baseline and candidate
reopened and verified every committed row. The request medians were
3.815 ms and 3.726 ms, with p95 of 3.993 ms and 4.007 ms respectively.
Together the write trials show mixed sync-bound timings.

The change passed 51 targeted tests, including ordered encoding, SQL
storage, indexes, and the SQLite oracle. Formatting and warnings-denied
library Clippy passed.

The baseline is source at `e9165c26`. [Raw evidence](raw-results.tar.gz)
includes binary hashes, the exact patch, trials, and reproduction scripts.
Run `python3 summarize.py .` from the extracted directory to regenerate
latency, write-window, CPU, and RSS measurements.

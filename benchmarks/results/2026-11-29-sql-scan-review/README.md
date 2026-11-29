# SQL scan and filter follow-up

The schema-guided SQL reader handles four required fields without a field
loop. It validates skipped fields, separators and the end of the row.
Checkpoint range observations record the log generation once per range
because a single state guard covers the observation. Each entry retains its
value location. Subsequent validation compares the generation and location,
including when a point read reuses a range observation.

The macOS query-phase sample covered scan, filter, grouping and joins.
It captured 176 leaf samples in row decoding, 50 in `pread`, 49 in verified
read-ahead slicing and 24 in integer key encoding. A packed decimal parser
experiment increased the ordinary macOS filter and group medians by 5.3%
and 12.1%, and the ordinary Pi warm scan median by 9.4%. It was dropped.
Testing the four-field reader alone on macOS reduced the ordinary scan
and filter medians by 5.4% and 2.7%. The combined candidate was measured
in separate rotated runs.

## Results

The Pi checkpoint candidate reduced scan and filter medians by 5.2% cold
and 6.6% warm. Ordinary warm filter improved 3.1%. Ordinary scan p95
increased on the Pi by 7.7% cold and 10.3% warm. The macOS scan and filter
medians improved by 1.2–1.7%. All six macOS warm grouping and join
medians remained below SQLite's. On the Pi, ordinary grouping and forward
join medians remained below SQLite's in both cache conditions, as did the
ordinary warm reverse join.

Whole-process CPU includes fixture creation and output verification.
Median CPU on the Pi fell from 9.672 s to 9.269 s, and peak RSS fell
from 21.20 MiB to 20.59 MiB. On macOS, CPU fell from 1.140 s to 1.100 s,
and peak RSS rose from 32.42 MiB to 32.94 MiB.

The ordinary Pi cold filter took 12.860 ms versus 3.614 ms in SQLite.
The equivalent cold scan took 12.944 ms versus 6.336 ms. Both EMDA
storage modes read 5,480,448 bytes per median cold query in this fixture,
versus 692,224 bytes in SQLite. Each warm Pi sample reported zero
physical reads. A more compact scan representation is the next format
experiment suggested by this evidence. The current candidate preserves
the existing persisted layout.

Three rotated rounds used 50,000 event rows and 64 lookup rows per
storage mode. The p50 and p95 below pool 90 independently checked
samples per case. The scan computes MIN, MAX and SUM across the table.
The filter scans the table and computes COUNT and SUM over qualifying
rows. SQLite 3.49.1 was embedded with WAL, FULL synchronous and an
8 MiB page cache. The Pi used Linux 6.12 on NVMe ext4 and CPUs 0–1.
This run includes SQLite as the external comparison. PostgreSQL and
pgrust are marked unavailable in these trials.

| Host | Store | Cache | Query | Baseline p50 / p95 (ms) | Candidate p50 / p95 (ms) | SQLite p50 / p95 (ms) | EMDA p50 change |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| mac | ordinary | warm | scan | 2.319 / 5.215 | 2.280 / 5.070 | 1.200 / 1.246 | -1.7% |
| mac | ordinary | warm | filter | 1.645 / 1.719 | 1.623 / 1.681 | 0.726 / 0.769 | -1.4% |
| mac | ordinary | warm | group | 1.964 / 2.103 | 1.976 / 2.062 | 3.302 / 3.425 | +0.6% |
| mac | ordinary | warm | join_group | 2.668 / 2.787 | 2.681 / 2.764 | 3.862 / 3.944 | +0.5% |
| mac | ordinary | warm | reverse_join_group | 2.442 / 2.560 | 2.432 / 2.550 | 3.870 / 3.962 | -0.4% |
| mac | checkpoint | warm | scan | 2.529 / 2.663 | 2.498 / 2.627 | 1.200 / 1.246 | -1.2% |
| mac | checkpoint | warm | filter | 2.432 / 2.526 | 2.396 / 2.500 | 0.726 / 0.769 | -1.5% |
| mac | checkpoint | warm | group | 2.711 / 2.868 | 2.702 / 2.803 | 3.302 / 3.425 | -0.3% |
| mac | checkpoint | warm | join_group | 3.445 / 3.557 | 3.434 / 3.538 | 3.862 / 3.944 | -0.3% |
| mac | checkpoint | warm | reverse_join_group | 3.192 / 3.400 | 3.176 / 3.300 | 3.870 / 3.962 | -0.5% |
| pi | ordinary | cold | scan | 13.015 / 13.104 | 12.944 / 14.107 | 6.336 / 6.513 | -0.5% |
| pi | ordinary | cold | filter | 12.916 / 13.731 | 12.860 / 13.065 | 3.614 / 3.932 | -0.4% |
| pi | ordinary | cold | group | 13.441 / 15.168 | 13.291 / 14.949 | 15.336 / 17.195 | -1.1% |
| pi | ordinary | cold | join_group | 16.016 / 18.492 | 15.557 / 15.784 | 17.310 / 17.985 | -2.9% |
| pi | ordinary | cold | reverse_join_group | 17.997 / 18.378 | 17.971 / 18.744 | 17.255 / 17.400 | -0.1% |
| pi | ordinary | warm | scan | 9.529 / 9.717 | 9.390 / 10.721 | 5.747 / 5.837 | -1.5% |
| pi | ordinary | warm | filter | 9.242 / 9.772 | 8.960 / 9.473 | 2.952 / 3.105 | -3.1% |
| pi | ordinary | warm | group | 10.475 / 12.133 | 10.342 / 12.127 | 14.600 / 16.194 | -1.3% |
| pi | ordinary | warm | join_group | 14.357 / 16.240 | 13.772 / 13.955 | 16.503 / 17.184 | -4.1% |
| pi | ordinary | warm | reverse_join_group | 15.182 / 15.782 | 15.100 / 16.737 | 16.512 / 16.624 | -0.5% |
| pi | checkpoint | cold | scan | 17.773 / 19.632 | 16.843 / 18.269 | 6.336 / 6.513 | -5.2% |
| pi | checkpoint | cold | filter | 17.423 / 18.346 | 16.512 / 18.175 | 3.614 / 3.932 | -5.2% |
| pi | checkpoint | cold | group | 18.144 / 20.742 | 17.169 / 19.097 | 15.336 / 17.195 | -5.4% |
| pi | checkpoint | cold | join_group | 20.773 / 24.116 | 19.849 / 20.159 | 17.310 / 17.985 | -4.4% |
| pi | checkpoint | cold | reverse_join_group | 22.745 / 25.261 | 21.645 / 24.167 | 17.255 / 17.400 | -4.8% |
| pi | checkpoint | warm | scan | 15.174 / 17.010 | 14.175 / 15.639 | 5.747 / 5.837 | -6.6% |
| pi | checkpoint | warm | filter | 14.479 / 15.259 | 13.521 / 15.144 | 2.952 / 3.105 | -6.6% |
| pi | checkpoint | warm | group | 15.847 / 18.338 | 14.817 / 16.800 | 14.600 / 16.194 | -6.5% |
| pi | checkpoint | warm | join_group | 19.367 / 20.588 | 18.422 / 18.780 | 16.503 / 17.184 | -4.9% |
| pi | checkpoint | warm | reverse_join_group | 20.390 / 22.767 | 19.295 / 21.615 | 16.512 / 16.624 | -5.4% |

## Reproduction and verification

The baseline build used engine and harness source at `3e9df7d4`.
The candidate used `3b4ca44c` and the archived `final.patch`.
The intervening changes affected documentation and Python benchmark tests.
The archive contains the binary fingerprints, workload, checked raw
rounds, sampled profile, and patches for the rejected and intermediate
variants. Run `python3 summarize.py .` in the extracted directory to
reproduce the table and resource summary.

The final candidate passed 54 release-mode tests for ordinary and checkpoint
read-set transactions, scans, SQL aggregation, joins and SQLite oracle
checks, plus eleven flat-reader unit tests. Formatting, whitespace checks
and library Clippy with denied
warnings passed on the final candidate, including library Clippy with
Rust 1.85.

[Download the benchmark evidence](raw-results.tar.gz).

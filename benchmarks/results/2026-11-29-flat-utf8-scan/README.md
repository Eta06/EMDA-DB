# Selective UTF-8 validation in analytical scans

The candidate removed the initial whole-record UTF-8 pass from the flat readers
and validated strings and numeric text as needed. A schema-guided reader reused
a field name only after matching its entire encoded prefix. The shared parser
change stayed out of the engine because throughput fell in the three-client
document workload.

Each host ran three alternating baseline/candidate pairs with 50,000 event rows
and 64 lookup rows per backend. Each process verified 30 samples per query and
temperature. The Pi ran on CPUs 0–1 with Linux 6.12 and ext4 on NVMe. The Pi
summary verifies positive physical read bytes for every cold query and zero for
its warm control. The macOS run covered warm queries only. Process CPU and peak
RSS include fixture setup and verification.

| Analytical resource | Baseline | Candidate | Change |
| --- | ---: | ---: | ---: |
| macOS CPU time | 1.979 s | 1.999 s | +1.0% |
| macOS peak RSS | 32.52 MiB | 32.44 MiB | −0.08 MiB |
| Pi CPU time | 15.499 s | 14.819 s | −4.4% |
| Pi peak RSS | 19.98 MiB | 20.69 MiB | +0.71 MiB |

The Pi document control ran three clients with 300 indexed replacements each
and nine reads per replacement. All six runs verified 500 documents after
reopening. Median throughput fell from 14,017 to 13,415 operations/s (−4.3%)
while median CPU rose from 137.0 to 139.8 ms. Median lookup latency improved
from 8.69 to 8.06 µs. With three pairs, the figures describe this fixture.

Two short macOS query-phase samples recorded 63 and 10 stack samples in
`from_utf8` for baseline and candidate, respectively. The entire analytical
process did not show a corresponding macOS CPU saving.

| Host | Store | Cache | Query | Baseline p50 (ms) | Candidate p50 (ms) | Change |
| --- | --- | --- | --- | ---: | ---: | ---: |
| mac | ordinary | warm | scan | 4.752 | 4.421 | -7.0% |
| mac | ordinary | warm | filter | 4.810 | 4.643 | -3.5% |
| mac | ordinary | warm | group | 5.794 | 5.503 | -5.0% |
| mac | ordinary | warm | join_group | 8.903 | 9.049 | +1.6% |
| mac | checkpoint | warm | scan | 5.892 | 5.553 | -5.8% |
| mac | checkpoint | warm | filter | 6.177 | 5.837 | -5.5% |
| mac | checkpoint | warm | group | 7.055 | 6.603 | -6.4% |
| mac | checkpoint | warm | join_group | 10.957 | 10.270 | -6.3% |
| pi | ordinary | cold | scan | 22.091 | 20.729 | -6.2% |
| pi | ordinary | cold | filter | 23.247 | 21.606 | -7.1% |
| pi | ordinary | cold | group | 26.906 | 24.848 | -7.7% |
| pi | ordinary | cold | join_group | 40.669 | 40.675 | +0.0% |
| pi | ordinary | warm | scan | 21.020 | 19.578 | -6.9% |
| pi | ordinary | warm | filter | 22.184 | 20.487 | -7.6% |
| pi | ordinary | warm | group | 25.644 | 23.736 | -7.4% |
| pi | ordinary | warm | join_group | 39.670 | 39.628 | -0.1% |
| pi | checkpoint | cold | scan | 28.239 | 26.282 | -6.9% |
| pi | checkpoint | cold | filter | 29.448 | 27.407 | -6.9% |
| pi | checkpoint | cold | group | 31.701 | 30.115 | -5.0% |
| pi | checkpoint | cold | join_group | 46.714 | 46.562 | -0.3% |
| pi | checkpoint | warm | scan | 27.258 | 25.271 | -7.3% |
| pi | checkpoint | warm | filter | 28.355 | 26.365 | -7.0% |
| pi | checkpoint | warm | group | 30.692 | 29.033 | -5.4% |
| pi | checkpoint | warm | join_group | 45.682 | 45.818 | +0.3% |

The experiment used source at `fd7c7309` plus the archived patch. The
analytical baseline binaries came from the cold SQLite fixture (engine source
`21087ffb`), and the document baseline came from the read-heavy document matrix
(engine source `45f934f2`). The intervening Rust change is in the optional
encrypted-backup module, which these default-feature benchmarks did not use.
All 16 targeted macOS tests passed, including the Unicode and malformed-input
regression and streaming scan coverage.

[Raw evidence](raw-results.tar.gz) includes individual results, process resource
counters, benchmark scripts, binary hashes, sample profiles, and the candidate
patch. Run `python3 summarize.py .` from the extracted directory to regenerate
the table and resource summaries.

# Schema-guided decoding for SQL join scans

After a join page reaches nine rows, the document visitor builds a layout
from the collection schema already loaded for the transaction. Each matching
compact row is checked while its scalars are decoded. Other rows use the
existing generic or full decoder. The join still checks row IDs, types and
the existing visit and output limits.

Across both backends, join medians fell 19.3–25.7% on macOS and 14.8–18.9%
on the Pi. SQLite led all matched medians. On the Pi, EMDA read 5,480,448
bytes per cold query in the median before and after this CPU change. SQLite
read 692,224 bytes.

| Process | Baseline CPU | Candidate CPU | Baseline peak RSS | Candidate peak RSS |
| --- | ---: | ---: | ---: | ---: |
| macOS, both EMDA stores | 2.447 s | 2.241 s | 314.33 MiB | 291.48 MiB |
| Pi, both EMDA stores | 19.289 s | 17.667 s | 25.88 MiB | 25.84 MiB |

The separate SQLite process recorded 0.413 s CPU and 5.77 MiB peak RSS on
macOS, and 3.577 s CPU and 9.31 MiB peak RSS on the Pi. Each EMDA process ran
both backends, while SQLite ran one. Totals include fixture setup and
verification.

Each host rotated the two EMDA binaries and SQLite 3.49.1 across three
rounds. Each fresh store held 50,000 events and 64 lookup rows. Queries
checked 30 timed results per cache condition. `join_group` probes the
lookup table by primary key. `reverse_join_group` scans events to build the
hash table for the join. It groups the same rows in the opposite join order.
There were 6,750 verified timings. Every accounted cold query issued
storage reads on the Pi's ext4 NVMe filesystem and its warm control read
zero bytes from storage. macOS measured warm queries only. SQLite used WAL
and full synchronization.

| Host | Store | Cache | Query | Baseline p50 / p95 (ms) | Candidate p50 / p95 (ms) | SQLite p50 / p95 (ms) | EMDA p50 change |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| mac | ordinary | warm | scan | 4.051 / 8.331 | 4.504 / 8.177 | 1.201 / 1.251 | +11.2% |
| mac | ordinary | warm | filter | 4.258 / 4.486 | 4.341 / 7.220 | 0.726 / 0.774 | +2.0% |
| mac | ordinary | warm | group | 5.094 / 5.337 | 5.124 / 5.395 | 3.302 / 3.467 | +0.6% |
| mac | ordinary | warm | join_group | 8.820 / 9.139 | 6.553 / 6.832 | 3.856 / 3.958 | -25.7% |
| mac | ordinary | warm | reverse_join_group | 7.814 / 8.126 | 5.932 / 6.229 | 3.864 / 4.012 | -24.1% |
| mac | checkpoint | warm | scan | 5.313 / 5.490 | 5.365 / 5.544 | 1.201 / 1.251 | +1.0% |
| mac | checkpoint | warm | filter | 5.596 / 6.635 | 5.614 / 5.813 | 0.726 / 0.774 | +0.3% |
| mac | checkpoint | warm | group | 6.405 / 10.563 | 6.439 / 6.680 | 3.302 / 3.467 | +0.5% |
| mac | checkpoint | warm | join_group | 10.104 / 10.318 | 8.157 / 8.397 | 3.856 / 3.958 | -19.3% |
| mac | checkpoint | warm | reverse_join_group | 9.377 / 9.717 | 7.517 / 7.923 | 3.864 / 4.012 | -19.8% |
| pi | ordinary | cold | scan | 19.669 / 22.218 | 19.775 / 19.965 | 6.341 / 6.843 | +0.5% |
| pi | ordinary | cold | filter | 20.776 / 23.846 | 21.175 / 24.228 | 3.612 / 3.642 | +1.9% |
| pi | ordinary | cold | group | 23.458 / 25.145 | 23.789 / 27.796 | 15.883 / 17.836 | +1.4% |
| pi | ordinary | cold | join_group | 39.799 / 44.276 | 32.372 / 34.483 | 17.160 / 18.407 | -18.7% |
| pi | ordinary | cold | reverse_join_group | 39.013 / 43.624 | 32.767 / 37.326 | 17.153 / 18.316 | -16.0% |
| pi | ordinary | warm | scan | 18.556 / 20.445 | 18.632 / 18.792 | 5.765 / 6.281 | +0.4% |
| pi | ordinary | warm | filter | 19.726 / 21.723 | 20.018 / 22.090 | 2.951 / 2.985 | +1.5% |
| pi | ordinary | warm | group | 22.311 / 24.136 | 22.744 / 25.923 | 15.125 / 16.887 | +1.9% |
| pi | ordinary | warm | join_group | 38.828 / 42.365 | 31.505 / 32.925 | 16.387 / 17.630 | -18.9% |
| pi | ordinary | warm | reverse_join_group | 38.056 / 40.998 | 31.857 / 34.929 | 16.368 / 17.561 | -16.3% |
| pi | checkpoint | cold | scan | 24.535 / 27.567 | 24.853 / 28.056 | 6.341 / 6.843 | +1.3% |
| pi | checkpoint | cold | filter | 25.644 / 29.389 | 25.922 / 26.186 | 3.612 / 3.642 | +1.1% |
| pi | checkpoint | cold | group | 27.922 / 32.227 | 28.403 / 32.894 | 15.883 / 17.836 | +1.7% |
| pi | checkpoint | cold | join_group | 45.180 / 50.656 | 37.290 / 42.191 | 17.160 / 18.407 | -17.5% |
| pi | checkpoint | cold | reverse_join_group | 45.375 / 50.871 | 38.654 / 43.107 | 17.153 / 18.316 | -14.8% |
| pi | checkpoint | warm | scan | 23.472 / 25.610 | 23.744 / 26.355 | 5.765 / 6.281 | +1.2% |
| pi | checkpoint | warm | filter | 24.585 / 27.539 | 24.788 / 25.136 | 2.951 / 2.985 | +0.8% |
| pi | checkpoint | warm | group | 26.876 / 30.184 | 27.350 / 30.839 | 15.125 / 16.887 | +1.8% |
| pi | checkpoint | warm | join_group | 44.188 / 48.456 | 36.268 / 40.085 | 16.387 / 17.630 | -17.9% |
| pi | checkpoint | warm | reverse_join_group | 44.386 / 49.112 | 37.602 / 42.393 | 16.368 / 17.561 | -15.3% |

## Controls and resident memory

The ordinary macOS scan median was 11.2% higher in the full fixture.
A separate scan-only run measured 4.018 → 4.122 ms ordinary and
5.226 → 5.365 ms checkpoint. The Pi non-join medians differed by at most
1.9%. The raw evidence preserves both macOS runs.

With only the reverse join selected, separate macOS processes reached
about 25 and 41 MiB peak RSS for one sample on the ordinary and checkpoint
stores respectively. After 100 samples, the candidate reached 315.2 MiB
ordinary and 292.6 MiB checkpoint. These are process high-water marks.

A separately instrumented build counted bytes requested through Rust's global
allocator. After warmup and 100 checked executions with the candidate,
live bytes after dropping each result grew by 864 bytes on the ordinary
store and 1,632 bytes on checkpoint. Median in-query live peaks were
12.81 and 13.94 MiB. The probe accounts for requested Rust heap bytes only.
The high process RSS remains a separate resource gap.

All 27 targeted join, aggregate, derived-table and SQLite-oracle tests
passed. The escaped-text test spans the schema-guided threshold on both
backends. Warnings-denied library Clippy and formatting checks passed.

The experiment uses source at `af0533c3` plus the archived patch. The
baseline binaries came from `5293f3b9`. The intervening systemd fix changed
deployment, scripts and documentation only. The [raw evidence](raw-results.tar.gz)
contains the trials, build metadata, exact patch and allocation probe.
Run `python3 summarize.py .` after extracting it to regenerate the main
latency and resource summaries.

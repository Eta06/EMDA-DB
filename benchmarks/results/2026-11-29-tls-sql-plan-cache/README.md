# Repeated SQL reads over hybrid TLS

Baseline `a999480fa3b466585ba7a40615c51fdedec55fe1` and candidate
`cb996dfd0727e86ee3cbd9286631188d775ea479` use separate locked release
server builds. On Apple M6 macOS 27.0, the Python client verifies a local
P-256 certificate and uses the default hybrid TLS configuration. The
timed credential can read one table. Each request uses a parameterized
aggregate query over 64 rows. An independent Python calculation verifies
every result with four rotating parameter sets.

Each build runs six separate disposable server processes, alternating
which build runs first and rotating the order of the workload cases.
There are 3,000 single-client repeated calls, 9,000 three-client
repeated calls and 3,000 single-client alternating calls per build.
The alternating control uses two SQL texts with identical meaning
to miss the single syntax cache entry. CPU is the median per-request
server process-tree CPU across the six runs. RSS is the median end-of-case
resident size. It is an endpoint measurement.

| Case | Before p50 / p95 (µs) | After p50 / p95 (µs) | Before → after server CPU (µs/call) | Before → after endpoint RSS (MiB) |
| --- | ---: | ---: | ---: | ---: |
| One client, repeat | 311.083 / 386.917 | 309.542 / 364.417 | 95.162 → 93.627 | 8.023 → 8.023 |
| Three clients, repeat | 394.959 / 488.750 | 392.667 / 487.292 | 103.234 → 100.403 | 8.102 → 8.070 |
| One client, alternate | 311.500 / 347.625 | 311.542 / 346.958 | 96.535 → 96.271 | 8.055 → 8.094 |

Server CPU fell in all six paired runs for both repeat cases. The
three-client CPU median fell 2.7% while its end-to-end p95 fell 0.3%.
The one-client endpoint p95 fell 5.8% in the pooled samples. The
alternating case showed little change.

The implementation stores execution plans with the open project SQL
store. It reuses plans for short repeated single-table read statements
and accounts without SQL row filters. Catalog entries are read from the
current transaction before a plan can be reused. Authorization and
deadline enforcement run on each request. Row-filtered requests use a
request-local cache. The TLS service continues to use canonical SQL
execution.

The TLS suite passed with regression checks for a warmed denied query,
two different row filters on the same SQL, and wildcard metadata
after an ALTER TABLE. Server lifecycle, encrypted backup, SQL aggregate
and SQLite differential tests also passed. Formatting, Clippy, a Rust
1.85 server check and packed library tests passed locally.

Build both revisions with
`cargo build --release --locked --features server --bin emda-server`.
Extract the [runner and raw samples](raw-results.tar.gz) and run
`PYTHONPATH=sdk/python:. python3.15 /path/to/measure.py /path/to/baseline /path/to/candidate /path/to/output`
from the repository root with an existing empty output directory.

# Concurrent SQL syntax misses

A disposable macOS arm64 build counted every `sql_read` syntax lookup
including warmups. The [driver](run.sh) patches archived sources only.
No instrumentation ships in the server. Each cell has four processes
making 48 warmups and 3,072 timed calls each. Four ABBA cycles per
comparison yield eight observations per arm. Counts include table
denials, which still require a syntax lookup before authorization.
These counts cannot measure lock contention or time spent binding plans.

Each cell in the three counter reports holds unrestricted hits, unrestricted
misses, scoped hits and scoped misses, in that order. A scratch-only
status call exchanges all four counters for zero between workloads.
The workload runner has already joined all four readers at this point.
Only one project is queried at a time. Each lookup miss here parses a
valid statement. Median miss rates over all four lanes are below.

| Comparison | Ordinary three | Ordinary mixed | Economy three | Economy mixed |
|---|---:|---:|---:|---:|
| 78fb219a FIFO → 3ef52c48 | 41.40 → 52.06% | 41.24 → 52.80% | 44.72 → 47.82% | 45.38 → 54.19% |
| 4bf5022c → 3ef52c48 | 50.94 → 51.96% | 52.07 → 52.78% | 47.68 → 47.86% | 53.75 → 53.77% |
| 3ef52c48 → adaptive prototype | 52.34 → 49.78% | 52.61 → 50.36% | 47.71 → 39.38% | 54.44 → 45.11% |

Two queries had a median of 0.02% in every comparison. Scheduling
varies across runs, so use the paired baseline in each row. Earlier
single-client rotation tests strongly favored second chances. With
multiple clients the interleaving changes and FIFO sometimes keeps the
next reader's statement. This is a plausible contributor to CPU cost.

## Experimental policy

[The prototype](adaptive.patch) inserts in FIFO order when another
request is in flight on the project at the end of a successful miss.
Otherwise it uses the two reference bits. In-flight requests may
include KV operations and denials. That makes this a coarse proxy
for competing SQL readers. The prototype is not enabled.

Separate runs without counters or status probes used six ABBA cycles
per binary order, following the [macOS timing method](../../README.md).
All 3,538,944 timed responses matched. Economy three-query CPU fell
0.94% (24/24 adjacent pairs) with 1.10% more reads/s and 0.77% lower
worst-reader p99. Mixed economy CPU fell just 0.13%. Ordinary mixed
CPU rose 0.72% (higher in 21/24 pairs). Ordinary three-query CPU rose
0.08%. This does not justify switching both profiles. An economy-only
variant should also be tested under unrelated concurrent KV traffic
and on Linux before adoption.

## Reproduction

Run `bash benchmarks/results/2026-12-13-sql-scope-load/success/probe/run.sh`
from the repository root to build temporary instrumented binaries and
verify the counts. Remove the printed temporary directory when done.
Run `tallies.py` directly to summarize the archived reports.
For timing, build 3ef52c48 with and without adaptive.patch in separate
archives, omitting instrument.py. Use the parent timing commands with
3ef52c48 first, then reverse order. The two reports are in timing/.
The parent compare.py checks the recorded hashes and both orders.

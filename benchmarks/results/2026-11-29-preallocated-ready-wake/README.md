# Early wake for the preallocated Store

The preallocated Store estimates the next small-write group from the
requests that completed or queued during its latest sync. It waits
until the expected requests arrive, a large write arrives or the
requested 25 µs window expires. The standard log uses its existing
collection path. Both data syncs and index publication still precede
acknowledgement for the preallocated log.

The [prior scheduler experiments](../2026-11-29-kv-collection-wake/README.md)
established the mode that this change enables for preallocated opens.
In the repeated two-binary control, the three-client mixed window
fell from 0.548 to 0.494 seconds. The 16-client mixed window fell
from 0.614 to 0.588 seconds.

## Matched stable competitors and repeat controls

The first comparison used three rotated rounds against Redis 8.12.0,
LMDB 1.0.2 and SQLite 3.54.1, plus the earlier preallocated build.
It verified 600,300 keys and exact values through reopen or Redis
restart in 135 cases. Both Store builds used a 2 MiB initialized
reserve and an 8 MiB ceiling. Redis ran over loopback TCP on separate
cores. Other engines used embedded calls. Process CPU and RSS include
setup and reopen. The repeat control alternated the two Store builds,
with 12 rounds for each mixed client count and 24 for batch. It
verified 1,224,000 keys across 96 runs.

| Comparison | Workload | Clients | Version | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Matched | mixed | 3 | Earlier Store | 0.542 / 0.565 / 0.616 | 546.450 | 5,490 | 64.0 | 3.69 |
| Matched | mixed | 3 | Early wake | 0.503 / 0.629 / 0.893 | 510.516 | 5,876 | 64.5 | 3.89 |
| Matched | mixed | 3 | SQLite | 0.466 / 1.222 / 1.454 | 2218.267 | 1,352 | 98.9 | 5.02 |
| Matched | mixed | 16 | Earlier Store | 0.589 / 1.050 / 2.588 | 615.240 | 26,006 | 216.6 | 9.17 |
| Matched | mixed | 16 | Early wake | 0.593 / 0.834 / 1.550 | 665.188 | 24,053 | 243.4 | 9.06 |
| Matched | mixed | 16 | SQLite | 0.469 / 1.149 / 1.471 | 10306.327 | 1,552 | 685.8 | 9.62 |
| Matched | batch | 16 | Earlier Store | 17.289 / 20.857 / 20.947 | 21.053 | 759,978 | 40.9 | 10.45 |
| Matched | batch | 16 | Early wake | 20.072 / 22.308 / 22.902 | 23.003 | 695,575 | 45.1 | 10.12 |
| Repeat | mixed | 3 | Earlier Store | 0.536 / 0.615 / 0.734 | 548.207 | 5,472 | 65.9 | 3.92 |
| Repeat | mixed | 3 | Early wake | 0.484 / 0.555 / 0.637 | 493.707 | 6,076 | 67.0 | 3.75 |
| Repeat | mixed | 16 | Earlier Store | 0.586 / 0.845 / 1.389 | 614.104 | 26,054 | 208.0 | 9.16 |
| Repeat | mixed | 16 | Early wake | 0.581 / 0.757 / 1.388 | 588.197 | 27,202 | 210.2 | 9.05 |
| Repeat | batch | 16 | Earlier Store | 17.859 / 23.111 / 29.968 | 20.617 | 776,077 | 41.1 | 10.37 |
| Repeat | batch | 16 | Early wake | 18.076 / 22.801 / 26.132 | 20.926 | 764,596 | 41.2 | 10.31 |

The three-client mixed median fell 7.2% in the matched matrix and
9.7% in the repeat control. That cell's p99 rose from 0.616 to
0.893 ms in the matched matrix and fell from 0.734 to 0.637 ms
in the repeat. The matched 16-client mixed completion and batch
windows rose 8.1% and 9.3%. In the repeat, mixed completion improved
4.2% with 1.1% more CPU, and the batch window rose 1.5%.
These runs show meaningful variation in the high-concurrency tails
and mixed completion. Single-request controls and all latency and
resource metrics are in [summary.json](summary.json).

The candidate led completion in nine of nine cells and write p50 in
seven of nine against the stable competitor rows of the matched
matrix. SQLite retained the lowest write p50 at three and 16 clients
in mixed work. The two single-client mixed wins from the earlier
preallocated run remain reproducible in this matrix.

## Verification and reproduction

Linux warnings-denied all-target Clippy and 667 tests passed,
including four preallocated quota, recovery, and maintenance cases,
eight atomic batch tests and 655 storage tests. The macOS benchmark
example compiled. The [raw archive](raw-results.tar.gz) includes
the two complete matrices, source hashes, commands and logs. Run the
[version-pinned example](../../../docs/BENCHMARKS.md#durable-kv-against-version-pinned-competitors)
with both `--baseline-preallocated` and `--candidate-preallocated`.

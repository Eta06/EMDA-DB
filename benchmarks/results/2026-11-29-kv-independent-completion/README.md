# Independent completion waits for durable KV

This Linux experiment gives each admitted request a private futex
epoch. A waiter snapshots the epoch while holding the queue mutex,
then releases the mutex before sleeping. A wake between snapshot
and sleep changes the epoch, so the waiter rechecks its predicate.
After successful publication, a completed request can return
without taking the queue mutex again. A waiter which may lead the
next group or needs a failure result still checks the shared state.
The Store keeps its existing two syncs, index publication, admission
limits and error outcomes.

Both experimental policies use the same binary. Shared retains the
condition variable with the queue mutex. Independent uses the
per-request signal. Original uses the published Store. SQLite 3.54.1
uses WAL and FULL synchronization. All cases use embedded calls
on Pi 5 NVMe ext4, pinned to CPUs 0–1. Both EMDA binaries use 2 MiB
initial capacity and an 8 MiB ceiling.

## First rotation

The first matrix verified 1,360,640 exact key/value pairs on reopen
across 300 cases. It covered 1, 3 and 16 clients. Each mixed client
issued 1,000 writes followed by immediate reads. Each batch client
wrote one atomic batch of 1,000 keys, and single-request controls
wrote one key per client. CPU and peak RSS include setup and reopen.

| Workload | Clients | Mode | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Mixed | 1 | Original | 0.484 / 0.510 / 0.553 | 487.871 | 2,050 | 38.6 | 3.09 |
| Mixed | 1 | Shared | 0.479 / 0.587 / 0.663 | 491.873 | 2,033 | 39.5 | 3.09 |
| Mixed | 1 | Independent | 0.475 / 0.500 / 0.513 | 489.960 | 2,041 | 38.4 | 3.08 |
| Mixed | 1 | Sqlite | 1.098 / 1.295 / 2.514 | 1009.600 | 990 | 48.7 | 4.33 |
| Mixed | 3 | Original | 0.483 / 0.515 / 0.698 | 497.088 | 6,035 | 67.5 | 3.84 |
| Mixed | 3 | Shared | 0.481 / 0.500 / 0.532 | 492.694 | 6,089 | 64.8 | 3.86 |
| Mixed | 3 | Independent | 0.486 / 0.627 / 0.686 | 491.044 | 6,109 | 65.6 | 3.89 |
| Mixed | 3 | Sqlite | 0.509 / 1.181 / 1.687 | 2349.203 | 1,277 | 151.8 | 5.02 |
| Mixed | 16 | Original | 0.573 / 0.810 / 1.370 | 577.925 | 27,685 | 207.0 | 9.11 |
| Mixed | 16 | Shared | 0.571 / 0.782 / 1.499 | 579.034 | 27,632 | 205.5 | 9.12 |
| Mixed | 16 | Independent | 0.548 / 0.607 / 0.870 | 565.177 | 28,310 | 198.3 | 9.09 |
| Mixed | 16 | Sqlite | 0.463 / 1.145 / 1.660 | 10337.750 | 1,548 | 605.8 | 9.62 |
| Batch | 16 | Original | 17.911 / 29.705 / 30.309 | 20.924 | 764,675 | 41.5 | 9.69 |
| Batch | 16 | Shared | 18.399 / 21.164 / 21.397 | 21.436 | 746,421 | 41.5 | 9.12 |
| Batch | 16 | Independent | 16.382 / 25.462 / 32.688 | 20.492 | 780,776 | 41.4 | 8.88 |
| Batch | 16 | Sqlite | 109.246 / 735.682 / 740.467 | 737.737 | 21,688 | 35.7 | 9.12 |

## Repeat rotation

Twelve mixed and 24 batch rounds covered the three Store variants,
with SQLite included again for three-client mixed work. The repeat
verified 2,196,000 exact pairs across 336 cases. The 16-client
same-binary comparisons were:

| Workload | Mode | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Mixed | Original | 0.576 / 0.773 / 1.375 | 585.974 | 27,305 | 206.4 | 9.11 |
| Mixed | Shared | 0.577 / 0.754 / 1.401 | 594.079 | 26,932 | 207.2 | 9.11 |
| Mixed | Independent | 0.560 / 0.723 / 1.240 | 572.872 | 27,929 | 199.6 | 9.12 |
| Batch | Original | 17.917 / 21.051 / 23.133 | 20.453 | 782,282 | 41.4 | 10.37 |
| Batch | Shared | 17.213 / 20.332 / 22.464 | 20.459 | 782,068 | 41.1 | 9.12 |
| Batch | Independent | 16.697 / 20.523 / 21.770 | 20.406 | 784,075 | 41.3 | 9.12 |

In the first rotation, independent signaling improved all five
16-client mixed p50s versus the shared mode. In the repeat it led
10 of 12, with a 21.1 µs median paired reduction. The repeat
16-client mixed window fell 3.6%, CPU fell 3.7%, and pooled p99
fell 11.5%. In the first rotation, SQLite still led median latency
by 86 µs. The three-client repeat pooled medians were 0.488 ms
for independent, 0.488 ms for original and 0.497 ms for SQLite.
Independent led SQLite in four of twelve individually paired
rounds, so that gap remains inconclusive.

Three-client mixed p99 rose from 0.673 to 1.065 ms versus shared
in the repeat. The 16-client batch p99 rose from 21.397 to
32.688 ms initially and fell from 22.463 to 21.770 ms in the
repeat. The candidate remains experimental. These tail movements
motivate a follow-up restricted to contended small writes.
[All rows and paired deltas](summary.json) include read percentiles,
CPU and peak RSS. [The stable-competitor matrix](../2026-11-29-preallocated-ready-wake/README.md)
reports Redis over loopback TCP separately from the embedded calls.

## Reproduction

Apply the archived generator to `9e9ee0c5` and format the
changed Rust source. Build both release examples with the
[pinned SQLite amalgamation](../2026-11-29-current-durable-kv/README.md).
The runner expects the original at `scale-smoke-store` and the
experimental binary at `kv-completion-signal/store`. Use a
disposable NVMe fixture. The [raw archive](raw-results.tar.gz)
contains the overlays, scripts, matrix data and fingerprints.

## Verification

On Linux, warnings-denied Clippy passed for the library and timing
example. Both modes passed 655 storage tests, eight atomic batch
tests, and four preallocated log tests. The storage tests include
injected group sync failure, rejection before admission, waking
queued and capacity waiters after poison, and a delayed queue head.
The changed Rust source passed formatting. These runs verify the
software paths and exact reopened fixtures. Physical power-cut
qualification of the preallocated layout remains open.

# Early wake during Linux KV group collection

This experiment changes when a leader ends the short collection window
for small writes. Each write still uses the quota-bounded
[preallocated Store](../2026-11-29-preallocated-store-api/README.md)
and waits for both independent data syncs and index publication.

The first version used the previous small group's size to wake the
leader once that many requests queued. A large write ended collection
early. A second version estimated concurrency from the sum of the
completed group and the small writes queued during its sync. Both used
a bounded condition-variable wait. The timed controls included the
published artifact, the same experimental build in sleep mode, and
SQLite 3.54.1 in WAL/FULL mode on Pi 5 NVMe ext4. Timings used CPUs 0–1.
The tight variants set timer slack to 1 ns in the benchmark controller
and inherited it in each child. Other cases used the measured 50 µs
default slack.

The first matrix verified 2,081,280 exact reopened keys and values
across 504 rotated cases. It measured 1,000 write/read pairs per client,
atomic batches of 1,000 keys, and one request per client. Redis and LMDB
were in the earlier linked matrix.

The second matrix verified another 1,080,000 keys and values across
162 cases of mixed and atomic batch work. Both matrices measured
one, three and 16 clients. Pooled latencies and medians of wall time,
CPU and peak RSS are in the [summary](summary.json).

## Mixed-workload controls

| Matrix | Clients | Mode | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Previous group | 3 | original | 0.535 / 0.572 / 0.990 | 0.558 | 5,372 | 67.7 | 3.95 |
| Previous group | 3 | event-25 | 0.492 / 1.033 / 1.288 | 0.726 | 4,130 | 81.5 | 3.89 |
| Previous group | 3 | event-5-tight | 0.490 / 0.976 / 0.998 | 0.710 | 4,225 | 79.7 | 3.91 |
| Previous group | 3 | sqlite | 0.498 / 1.188 / 1.407 | 2.191 | 1,369 | 96.5 | 5.02 |
| Previous group | 16 | original | 0.584 / 0.646 / 1.119 | 0.612 | 26,126 | 207.2 | 9.16 |
| Previous group | 16 | event-25 | 0.567 / 0.613 / 0.685 | 0.576 | 27,762 | 207.7 | 9.08 |
| Previous group | 16 | event-5-tight | 0.982 / 1.415 / 3.525 | 0.921 | 17,367 | 297.5 | 9.25 |
| Previous group | 16 | sqlite | 0.462 / 1.131 / 1.391 | 10.136 | 1,579 | 614.6 | 9.62 |
| Inferred concurrency | 3 | original | 0.536 / 0.691 / 1.083 | 0.546 | 5,498 | 65.6 | 3.91 |
| Inferred concurrency | 3 | event-25 | 0.480 / 0.499 / 0.516 | 0.490 | 6,117 | 67.4 | 3.86 |
| Inferred concurrency | 3 | sqlite | 0.475 / 1.207 / 1.512 | 2.240 | 1,339 | 112.8 | 5.02 |
| Inferred concurrency | 16 | original | 0.585 / 0.891 / 1.559 | 0.608 | 26,320 | 208.1 | 9.17 |
| Inferred concurrency | 16 | event-25 | 0.575 / 0.828 / 1.192 | 0.577 | 27,727 | 207.7 | 9.09 |
| Inferred concurrency | 16 | sqlite | 0.461 / 1.132 / 1.450 | 10.169 | 1,573 | 611.6 | 9.62 |

The first version reached 0.490 ms write p50 at three clients with
tight timer slack, ahead of SQLite's 0.498 ms in that matrix. Its
window increased from 0.558 to 0.710 seconds versus the original
Store. A short-window trace showed 1,501 pairs of syncs for 3,000
writes versus 1,001 in the sleep control. The first version's
25 µs default-slack setting improved the 16-client window by
5.9% and p99 by 38.8% from the original. Tight timer slack made
16-client latency and throughput worse.

The second version's 25 µs default-slack setting reduced three-client
p50 by 10% and p99 by 52%. The window fell from 0.546 to 0.490
seconds. SQLite's write p50 was still about 6 µs lower in this
second match. At 16 clients, the window fell from 0.608 to 0.577
seconds and p99 from 1.559 to 1.192 ms. The 16-client batch window
rose from 20.546 to 20.704 ms. Single-client mixed medians and
windows fell within 1% of the original with this setting.

## Sync diagnostics

Nine traced Store fixtures verified another 60,000 keys. The log and
witness data-sync interval medians at 16 clients were between
0.471 and 0.488 ms. These intervals run from the first call's start
to the last call's return and are separate from the elapsed-time
matrix. The traces show the remaining device cost even when most
writes share one group.

A separate two-file experiment compared using a thread,
plain io_uring, and io_uring submitted with
[`IOSQE_ASYNC`](https://raw.githubusercontent.com/axboe/liburing/liburing-2.8/man/io_uring_enter.2).
The experiment waited for both data-sync completions and verified
38,400 exact records after reopen. At a stride of 128 bytes,
threading, plain io_uring and forced async measured 0.459, 0.857
and 0.861 ms total p50. Forced async with early writeback reached
0.481 ms and 0.904 ms p99, versus 0.639 ms threaded p99. This
file diagnostic favors the existing threaded sync for these inputs.

## Reproduction

Use the preallocated Store at `ebaf883d`. In a disposable Linux
checkout, apply the archived experiment generator to
`src/store/commit.rs` and build the example as `event-window-store`.
Apply the concurrency estimator to that source, rebuild as
`event-window-inferred`, and run the corresponding archived
controllers. File-level diagnostics used liburing 2.8 from the
[growing log experiments](../2026-11-29-growing-durable-kv/README.md).
The [raw archive](raw-results.tar.gz) includes the tested sources,
binary hashes, sample data and traces.

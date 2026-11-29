# Durable KV commit phases and group collection

These measurements use the [fixed-capacity Store experiment](../2026-11-29-preallocated-kv-store/README.md)
on Raspberry Pi 5 NVMe ext4. They add timestamp samples at admission,
flush start, sync start and end, and index publication. The writes use
real Store operations and the same mixed workload. The instrumented
build adds sample collection to the timed path and emits traces after
the timed window. Use these results for phase and same-build
comparisons.

## Where the time went

| Clients | Queue p50 / p95 (µs) | Encode append and prepare p50 (µs) | Sync p50 / p95 (µs) | Index publication p50 (µs) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 0.19 / 0.72 | 4.35 | 470.48 / 514.54 | 0.61 |
| 3 | 0.30 / 480.72 | 4.74 | 463.43 / 482.59 | 1.00 |
| 16 | 494.00 / 689.89 | 7.33 | 485.57 / 624.89 | 5.41 |

Queue time includes admission to flush start, excluding earlier
request preparation. The append phase includes the append and batch
publication preparation. Three-client queue behavior varied by round.
In the separate paired test below, the three-client no-delay cell had
a queue p50 of 450 µs. Nine phase runs checked 60,000 exact keys and
values after reopen.

## Short group collection window

The isolated scheduling trial requests a short sleep before taking
the next group after any group larger than one. It releases the
coordinator mutex during the wait and retains the leader reservation,
queue order and successful-sync requirement. Each 0, 5 or 30 µs
setting ran three times in rotated order, for 27 runs and 180,000
verified reopened keys. With the ordinary Linux timer setting, a
requested 5 µs wait corresponded to a 57 µs median queue delay at
three clients.

| Clients | Requested window (µs) | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | Process CPU (s) | Peak RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 0 | 0.474 / 0.572 / 0.612 | 0.487 | 2,052 | 0.057 | 3.17 |
| 1 | 5 | 0.474 / 0.492 / 0.506 | 0.484 | 2,065 | 0.056 | 3.19 |
| 1 | 30 | 0.483 / 0.570 / 0.831 | 0.494 | 2,023 | 0.062 | 3.19 |
| 3 | 0 | 0.933 / 1.120 / 1.467 | 0.892 | 3,365 | 0.125 | 4.08 |
| 3 | 5 | 0.530 / 0.549 / 0.580 | 0.539 | 5,570 | 0.097 | 4.05 |
| 3 | 30 | 0.563 / 0.589 / 0.730 | 0.574 | 5,228 | 0.098 | 4.05 |
| 16 | 0 | 1.025 / 1.394 / 2.003 | 1.023 | 15,642 | 0.362 | 9.64 |
| 16 | 5 | 0.583 / 0.917 / 1.347 | 0.602 | 26,590 | 0.323 | 9.61 |
| 16 | 30 | 0.618 / 0.852 / 2.179 | 0.625 | 25,581 | 0.325 | 9.55 |

Process CPU includes post-window trace output. Single-client runs have
no intentional scheduling delay. Those rows show host and sampling
variation. Under concurrency, the 5 µs setting reduced queue p50 to
57 µs at three clients and 42 µs at 16, and cut the 16-client window
by 41%. The [previous matched competitor run](../2026-11-29-preallocated-kv-store/README.md)
measured SQLite's write medians at 0.474 and 0.462 ms for three and
16 clients, respectively.

A second 27-run rotation kept the requested window at 5 µs and varied
Linux timer slack in the benchmark process. Shrinking slack from the
default to 1 ns moved the three-client median from 0.535 to 0.486 ms
and queue p50 from 57 to 7 µs. Its p99 increased from 0.613 to 1.060 ms.
At 16 clients, median latency rose from 0.594 to 0.617 ms and total
window from 0.717 to 0.831 seconds. This tuning did not consistently
improve the timetable across client counts.

## File writeback diagnostic

On the same ext4 volume, separate from the Store tests, an ordered
writeback of initialized record bytes followed by a marker data sync
measured 0.461 / 0.476 / 0.483 ms across p50, p95, p99. The parallel
two-data-sync control measured 0.487 / 0.603 / 0.635 ms, and ordered
two-data-sync control measured 0.858 / 0.900 / 1.034 ms. Nine runs
verified 9,000 reopened records. Linux's
[sync_file_range documentation](https://www.kernel.org/pub/linux/docs/man-pages/book/man-pages-6.16.pdf)
excludes disk cache flushes from that operation. The
[ext4 implementation](https://github.com/torvalds/linux/blob/v6.12/fs/ext4/fsync.c)
illustrates why a same-device marker sync can sometimes also order
prior writeback. The diagnostic does not certify that behavior for
cross-inode durability or power loss.

## Reproduction

Apply the source patch from the
[fixed-capacity experiment](../2026-11-29-preallocated-kv-store/README.md)
to a disposable checkout at revision `686cf6be`, then apply the
archived `instrument_commit.py` to that checkout. Build the release
`durable_kv_write_bench` example. The archive's `run_commit_phases.sh`
uses this example as `preallocated-profile` in the scratch root.
Apply `probe_grace.py` to the instrumented checkout, rebuild and
place the example at `preallocated-grace` for the archived Python
runners. The `phases`, `grace`, and `timers` directories in the
archive contain per-run exact reopen counts and traces, with CPU and
RSS in the paired runs. The [summary](summary.json) covers the
420,000 reopened Store entries plus separate file diagnostics.
The [raw archive](raw-results.tar.gz) includes the scripts and sample
data. The production engine has no scheduling or storage change
from this experiment.

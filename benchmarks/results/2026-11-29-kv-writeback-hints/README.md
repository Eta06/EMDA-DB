# Early writeback in the preallocated KV Store

The experiment tried starting buffered writeback when appending the
log, when writing the independent boundary, or at both points.
Both file data syncs and index publication still preceded
acknowledgement. The first matrix briefly favored early log
writeback at three clients. The repeat comparison showed no stable
median improvement and a slower 16-client window. The experimental
hint remains in the archived source.

Linux documents `sync_file_range(SYNC_FILE_RANGE_WRITE)` as a way
to start writeback. The Store continued to require `fdatasync` on
both files. [Linux sync_file_range documentation](https://man7.org/linux/man-pages/man2/sync_file_range.2.html)

## Exact reopen and latency

The Pi 5 NVMe ext4 matrix used 1, 3 and 16 clients on CPUs 0–1.
It rotated the published Store from `874774e0`, the experimental
build with and without hints, and SQLite 3.54.1 with WAL/FULL.
The original [matched Redis and LMDB measurements](../2026-11-29-preallocated-ready-wake/README.md)
are separate. All engines in this experiment used embedded calls.
Both Store builds used a 2 MiB reserve and an 8 MiB ceiling.

The 450 cases covered mixed work, 1,000-key atomic batches and single
requests. They verified 2,040,960 reopened keys and values. The
36 repeat cases rotated the same experimental binary in no-hint and
log-hint modes alongside SQLite. They verified another 342,000 keys.

| Matrix | Clients | Mode | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Matrix | 3 | original | 0.498 / 0.587 / 0.976 | 0.523 | 5,740 | 88.0 | 3.89 |
| Matrix | 3 | none | 0.494 / 0.584 / 0.682 | 0.509 | 5,899 | 67.3 | 3.78 |
| Matrix | 3 | log | 0.486 / 0.556 / 0.800 | 0.497 | 6,038 | 62.1 | 3.88 |
| Matrix | 3 | sqlite | 0.493 / 1.193 / 1.381 | 2.219 | 1,352 | 118.8 | 5.02 |
| Matrix | 16 | original | 0.582 / 0.627 / 0.719 | 0.592 | 27,012 | 202.9 | 8.98 |
| Matrix | 16 | none | 0.575 / 0.763 / 1.445 | 0.586 | 27,317 | 207.0 | 9.11 |
| Matrix | 16 | log | 0.573 / 0.736 / 1.281 | 0.577 | 27,737 | 204.2 | 9.11 |
| Matrix | 16 | sqlite | 0.465 / 1.129 / 1.375 | 10.208 | 1,567 | 607.5 | 9.62 |
| Repeat | 3 | none | 0.490 / 0.622 / 0.700 | 0.498 | 6,023 | 66.9 | 3.72 |
| Repeat | 3 | log | 0.490 / 0.595 / 0.965 | 0.504 | 5,958 | 75.5 | 3.86 |
| Repeat | 3 | sqlite | 0.490 / 1.209 / 1.508 | 2.281 | 1,315 | 116.9 | 5.01 |
| Repeat | 16 | none | 0.580 / 0.747 / 1.380 | 0.587 | 27,279 | 207.0 | 9.11 |
| Repeat | 16 | log | 0.586 / 0.793 / 1.498 | 0.623 | 25,698 | 222.4 | 9.07 |
| Repeat | 16 | sqlite | 0.462 / 1.135 / 1.361 | 10.194 | 1,570 | 611.6 | 9.62 |

The first three-client log-hint median was 0.486 ms versus SQLite's
0.493 ms. In the repeat matrix, all three-client medians were
within 0.6 µs of one another. Log-hint p99 rose 38% versus the
no-hint control in the repeat, and CPU increased 13%. At 16
clients, the repeat log-hint window rose 6.2% with 7.4% more CPU.
The first 16-client log-hint batch window improved from 21.053
to 18.218 ms versus no hint, while p99 increased from 21.511 to
35.789 ms. Summary metrics include all run populations and
controls.

## Durability controls

Twelve separate syscall traces verified 80,000 exact reopened keys.
Every traced group called `fdatasync` on each inode. The requested
hints appeared on their respective files. Traced timing is excluded
from the benchmark tables.

For the log-hint mode, two fault fixtures paused one file's data sync
at a time while the other finished. Neither process acknowledged
the pending write. Both fixtures verified 64 records after a same-boot
process kill and reopen. An injected EIO in the log's early writeback
left the prior boundary intact and the update outcome unknown.
The open instance rejected further access. After reopening with the
injector removed, the full pending record was validated and adopted.
Two opens verified all 64 keys. Physical power-loss qualification
remains open.

## Reproduction

Start from `874774e034f05d01c1094985973b3efbf5a44c56` in a
disposable Linux aarch64 glibc checkout. Apply the archived
`writeback.py` generator to `src/log/preallocated.rs`. Build the
release `durable_kv_write_bench` example against the
[version-pinned SQLite amalgamation](../2026-11-29-current-durable-kv/README.md).
The [summary](summary.json) records all metrics.
The [raw archive](raw-results.tar.gz) contains the generated source,
benchmark controllers, exact source and binary hashes, traces and
fault fixtures.

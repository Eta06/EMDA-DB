# Growing durable KV log with an independent boundary

This Raspberry Pi 5 NVMe ext4 experiment adds capacity growth and
validated pending-tail recovery to the
[fixed-capacity Store experiment](../2026-11-29-preallocated-kv-store/README.md).
It uses the current small-write scheduler in both EMDA builds. At 16
clients the mixed work took 0.616 seconds, compared with 1.225 seconds
for the production V3 layout. The prototype closed two of the four
original latency and completion gaps in the matched run.

## Matched results

Three rotated rounds used the
[version-pinned configuration](../2026-11-29-current-durable-kv/README.md).
The 135 runs covered mixed reads and writes, one request and 1,000-key
atomic batches. Reopen or Redis restart checked 600,300 exact keys and
values. Embedded runners and Redis clients ran on CPUs 0–1. The Redis
server ran over local TCP on CPUs 2–3.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | Client CPU (s) | Client peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA V3 | 1.085 / 1.277 / 2.086 | 1.107 | 903 | 0.038 | 2.92 |
| 1 | Growing Store | 0.477 / 0.494 / 0.556 | 0.488 | 2,049 | 0.036 | 3.22 |
| 1 | SQLite 3.54.1 | 1.092 / 1.321 / 1.706 | 0.999 | 1,001 | 0.038 | 4.27 |
| 1 | LMDB 1.0.2 | 1.000 / 1.049 / 1.715 | 1.026 | 975 | 0.118 | 18.12 |
| 1 | Redis 8.12.0 | 1.213 / 1.584 / 4.905 | 1.360 | 735 | 0.677 | 31.61 |
| 3 | EMDA V3 | 1.104 / 1.204 / 1.289 | 1.121 | 2,677 | 0.051 | 3.52 |
| 3 | Growing Store | 0.536 / 0.556 / 0.593 | 0.549 | 5,469 | 0.060 | 4.03 |
| 3 | SQLite 3.54.1 | 0.498 / 1.187 / 1.321 | 2.225 | 1,349 | 0.104 | 4.95 |
| 3 | LMDB 1.0.2 | 3.054 / 5.909 / 8.950 | 3.227 | 930 | 0.348 | 18.81 |
| 3 | Redis 8.12.0 | 2.102 / 2.789 / 6.773 | 3.389 | 885 | 1.080 | 32.97 |
| 16 | EMDA V3 | 1.170 / 1.316 / 2.339 | 1.225 | 13,065 | 0.196 | 8.64 |
| 16 | Growing Store | 0.580 / 0.642 / 1.132 | 0.616 | 25,971 | 0.206 | 9.42 |
| 16 | SQLite 3.54.1 | 0.464 / 1.161 / 1.487 | 10.141 | 1,578 | 0.666 | 9.63 |
| 16 | LMDB 1.0.2 | 16.451 / 35.247 / 47.168 | 17.184 | 931 | 1.543 | 25.72 |
| 16 | Redis 8.12.0 | 2.551 / 4.362 / 10.098 | 5.596 | 2,859 | 4.998 | 41.75 |

The mixed workload writes and reads back 1,000 keys per client. Latency
pools all samples and the other columns report medians across runs.
CPU and RSS include client setup and reopen. The 16-client Redis server
used 0.701 seconds of cgroup CPU in the window and peaked at 26.81 MiB.

The prototype led completion in nine of nine cells and write p50 in
five of nine against the three stable competitors. The prototype's
mixed write p50 was 7.7% and 24.9% above SQLite at three and 16
clients. The
prototype's 16-client mixed CPU and RSS increased by 4.9% and 9.0%
over V3. The three- and 16-client atomic batch windows increased
from 5.198 to 5.866 ms and 20.894 to 25.805 ms compared with V3.
Capacity expansion adds a synchronous allocation step. This run
does not isolate its contribution to the batch slowdown.

## Recovery and capacity

The disposable log starts at 256 KiB and grows in 256 KiB increments
to a fixture cap of 128 MiB. Growth initializes storage and
synchronizes the new extent before appending a record into it.
The logical end remains separate from physical padding. A normal
write waits for both the log and independent boundary data syncs and
publishes the index before acknowledgement. On reopen, record headers
locate the logical end beyond the witness. The ordinary replay and
confirmation path validates the full records before persisting a
complete pending tail. Nonzero bytes past the discovered end prevent
open.

Sixteen recovery cases checked exclusive open, process death after
acknowledged growth, death and injected ENOSPC during extension,
complete pending batch adoption, partial pending batch rejection,
witness identity and symlink checks, raw log truncation and same-length
rollback, and EIO in either sync. In the partial growth cases, previously
acknowledged keys reopened and a later writer extended the store.
These cases checked 1,226 exact reopened keys.

Another 108 batch-prefix cuts and 36 one-bit changes in the encoded
boundary failed closed without changing either file. Reinstating
the complete pending batch verified another 66 keys and durably
advanced the boundary. The tests use process and byte-level faults.
Physical power-cut qualification, production format detection, backup,
compaction, and project resource accounting still need coverage.

## File synchronization diagnostic

Thirty-two two-file cases used prewritten ext4 blocks and verified
38,400 exact records on reopen. Both flush completions are required
for every timing. At 128-byte stride, a worker thread measured
0.467 / 0.513 / 0.542 ms p50 / p95 / p99. Submitting both data syncs
through [io_uring](https://github.com/axboe/liburing/blob/liburing-2.8/man/io_uring_prep_fsync.3)
measured 0.860 / 0.903 / 0.975 ms. An early writeback hint with both
threaded syncs measured 0.455 / 0.520 / 0.872 ms. The Store experiment
uses its threaded barriers without the hint. These timings describe
two local files and include no Store or wire processing.

## Reproduction

Start from `9d954f8970c492ea53dcdf82fec6f4bb7455ef0d` in a disposable
Linux checkout and apply the archived `growing-source.patch`. The
archive contains exact source hashes, the fixture build and test
sources, the two benchmark controllers and raw traces. The file
diagnostic uses liburing 2.8 from its upstream release tag, with
archive SHA-256
`3ed7891d1b2bbe743ef3fb6d0a4970e630aa02d7c7bd3b0212791fb7be815984`.
The [summary](summary.json) includes all workload cells and
binary digests. See [raw-results.tar.gz](raw-results.tar.gz) for
individual samples and recovery outcomes.

# One-inode preallocated KV synchronization on Pi 5

This isolated Linux Store prototype puts the current checksummed boundary
in the first 4 KiB of the preallocated records file. Logical record
offsets remain relative to the log header. The separate immutable
identity anchor stays in place. After append, one `fdatasync` covers
the record range and boundary range before index publication or
acknowledgement. Both EMDA modes use the same binary. The control
keeps its separate boundary and two parallel `fdatasync` calls.
This prototype writes disposable stores with a different on-disk
layout from the control.

The three targeted integration tests cover boundary-block quota
accounting and concurrent ownership, reopening and adopting a complete
pending record, and rejecting a corrupt boundary or a missing record
within the witnessed range. The initial quota fixture exposed a mismatch
between admission and the physical ceiling. The revised build subtracts
the 4 KiB boundary block from the logical admission budget and passed
the same fixture. The final run includes warnings-denied all-target
Clippy and 41 neighboring storage and transaction tests.

## Direct write and sync probe

A standalone C probe wrote synthetic fixed 112-byte records and a
36-byte marker. Each sample timed the positioned writes and sync calls.
Five rotations with groups of one, three and 16 used the same Pi 5
NVMe ext4 filesystem and CPUs 0–1. Each case contained 600 groups.
The check reopened and compared all 180,000 exact synthetic records
and each case's final marker. These samples measure a storage layout
under controlled writes, outside the Store coordinator.

| Group | Layout | p50 / p95 / p99 (µs) | Median paired p50 delta vs parallel (µs) |
| ---: | --- | ---: | ---: |
| 1 | parallel | 458.02 / 475.02 / 490.24 | +0.00 |
| 1 | combined | 437.26 / 472.30 / 531.93 | -21.07 |
| 1 | ordered | 848.93 / 881.28 / 897.48 | +398.92 |
| 3 | parallel | 466.52 / 486.56 / 497.31 | +0.00 |
| 3 | combined | 451.63 / 466.65 / 473.69 | -15.57 |
| 3 | ordered | 852.89 / 890.89 / 908.59 | +379.49 |
| 16 | parallel | 473.19 / 494.98 / 510.24 | +0.00 |
| 16 | combined | 450.89 / 471.76 / 479.98 | -18.74 |
| 16 | ordered | 857.15 / 887.85 / 907.39 | +380.18 |

## Matched embedded Store workloads

All 87 cases wrote 1,000 distinct keys per client with a 64-byte value
and checked an immediate read after each durable write. They reopened
to verify 492,000 exact pairs. SQLite used the pinned 3.54.1 binary,
WAL/FULL and a 15-second busy timeout. CPUs 0–1, the Pi NVMe file
system and the client workload match the earlier
[pinned comparison](../2026-11-30-kv-pi-inline-queue-matched/README.md).

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | parallel | 475.78 / 508.41 / 533.55 | 1.46 / 2.76 / 4.19 | 480.48 | 2,081 | 0.039 | 2.97 |
| 1 | inline | 448.85 / 477.91 / 503.63 | 1.31 / 2.70 / 4.07 | 454.10 | 2,202 | 0.029 | 2.95 |
| 1 | sqlite | 1095.66 / 1213.68 / 1353.74 | 5.17 / 9.30 / 12.46 | 1,002.20 | 998 | 0.040 | 4.38 |
| 3 | parallel | 485.87 / 513.42 / 558.11 | 1.50 / 2.41 / 2.91 | 497.15 | 6,034 | 0.067 | 3.50 |
| 3 | inline | 467.65 / 500.65 / 541.46 | 1.37 / 2.13 / 3.85 | 477.64 | 6,281 | 0.051 | 3.47 |
| 3 | sqlite | 468.24 / 1167.94 / 1309.09 | 4.26 / 7.00 / 10.43 | 2,202.48 | 1,362 | 0.100 | 5.06 |
| 16 | parallel | 561.07 / 645.94 / 712.54 | 1.43 / 16.78 / 36.46 | 573.21 | 27,913 | 0.193 | 7.17 |
| 16 | inline | 538.54 / 620.42 / 724.42 | 1.41 / 11.04 / 31.05 | 556.68 | 28,742 | 0.178 | 6.75 |
| 16 | sqlite | 461.41 / 1113.72 / 1206.79 | 4.30 / 7.00 / 9.81 | 9,949.94 | 1,608 | 0.520 | 10.14 |

| Clients | Inline against | Write p50 wins | Write p99 wins | Read p95 wins | Completion wins | Median paired write p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | parallel | 7/7 | 6/7 | 6/7 | 6/7 | -28.02 |
| 1 | sqlite | 7/7 | 7/7 | 7/7 | 7/7 | -646.04 |
| 3 | parallel | 13/15 | 10/15 | 11/15 | 15/15 | -18.55 |
| 3 | sqlite | 8/15 | 15/15 | 15/15 | 15/15 | -0.41 |
| 16 | parallel | 6/7 | 5/7 | 6/7 | 6/7 | -22.94 |
| 16 | sqlite | 0/7 | 7/7 | 2/7 | 7/7 | +67.52 |

The inline build lowered the write median against the same-binary
parallel control at all three client counts. Its three-client pooled
write median was 0.59 µs below SQLite and it won eight of fifteen
paired rounds. The median paired difference was 0.41 µs in its favor.
SQLite led the sixteen-client write median in all seven rounds.
Sixteen-client inline write p99 increased from 712.54 to 724.42 µs
against the EMDA control. Inline completed the three-client fixture
in about 0.478 seconds versus 2.202 seconds for SQLite.

## Synchronization failure and crash replay

The Pi fault injector held the real combined-inode sync and observed
no acknowledgement while held. It then released the sync, observed
one successful sync followed by acknowledgement, and reopened 65
exact pairs. An injected `EIO` returned an unknown outcome and left
the live instance unavailable for subsequent reads or writes. A
fresh same-boot open verified 65 exact pairs there too.

An ARM64 VM used device-mapper log-writes and fresh ext4 ordered
images. The acknowledgement cut reopened with exactly 80 keys
in both captures. The cut held before the actual sync reopened
with exactly 80. The cut held after the sync returned, before
the caller could acknowledge, reopened with 81. This verifies
321 exact pairs across four specified flush cuts. These cuts do
not cover arbitrary torn or reordered writes during the syscall.
The inline layout remains a prototype pending physical recovery
and stable paired latency evidence.

The subsequent [single-file rollback test](../2026-11-30-kv-single-inode-rollback/README.md)
showed the inline boundary can roll back with the data, exposing
loss that the independent marker detected. The prototype does
not qualify as a replacement for the two-file preallocated mode.

[Software replay details](replay-summary.json) ·
[Original block replay method](../2026-11-29-kv-preallocated-block-replay/README.md)

## Reproduction

Apply the archived source changes on top of the
[completion cleanup prototype](../2026-11-30-kv-completion-cleanup/README.md).
The recorded build used the pinned SQLite amalgamation binary
from the earlier matched comparison. On Linux in a disposable
directory, `EMDA_PROBE_INLINE_WITNESS=1` selects the inline layout.
The microprobe uses a native C compiler and Python.
The archive contains both controller scripts, source changes,
the fault and replay tools, hashes and all raw samples.

[Summary and paired deltas](summary.json) · [Raw results](raw-results.tar.gz)

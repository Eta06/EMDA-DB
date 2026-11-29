# Completion wakes gated on small-write contention

This experiment enables the per-request Linux completion futex only
for preallocated small writes when the most recent group estimate is
at least four. The timed controls include the published Store and
three modes in one patched binary: shared condition-variable waits,
always-independent waits and selective independent waits. All modes
keep the existing durability barriers and publish the index before
acknowledging writes.

## Matched measurement

Pi 5 NVMe ext4, CPUs 0–1, embedded SQLite 3.54.1 WAL/FULL, 2 MiB
EMDA initialized reserve and 8 MiB ceiling. Five rotated mixed rounds
at one, three, eight and 16 clients were followed by batch and
single-request controls at one, three and 16 clients. The matrix
verified exactly 1,900,800 pairs after reopen across 400 cases. CPU
and peak RSS include setup and reopen.

| Clients | Mode | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 3 | Original | 0.493 / 0.799 / 2.039 | 559.838 | 5,359 | 66.9 | 3.78 |
| 3 | Shared | 0.506 / 1.479 / 2.330 | 711.011 | 4,219 | 66.2 | 3.84 |
| 3 | Independent | 0.504 / 1.380 / 2.313 | 590.020 | 5,085 | 69.3 | 3.89 |
| 3 | Selective | 0.508 / 1.203 / 2.249 | 665.086 | 4,511 | 69.2 | 3.89 |
| 3 | Sqlite | 0.565 / 1.800 / 2.806 | 2628.002 | 1,142 | 108.3 | 5.02 |
| 8 | Original | 0.551 / 1.326 / 2.523 | 692.170 | 11,558 | 163.8 | 5.88 |
| 8 | Shared | 0.530 / 1.042 / 2.152 | 589.717 | 13,566 | 117.7 | 5.86 |
| 8 | Independent | 0.532 / 1.373 / 2.409 | 680.901 | 11,749 | 116.8 | 5.88 |
| 8 | Selective | 0.520 / 0.871 / 2.152 | 592.291 | 13,507 | 118.1 | 5.88 |
| 8 | Sqlite | 0.506 / 1.679 / 2.604 | 6357.721 | 1,258 | 342.5 | 6.62 |
| 16 | Original | 0.592 / 1.324 / 2.703 | 618.836 | 25,855 | 235.7 | 9.08 |
| 16 | Shared | 0.591 / 1.233 / 2.503 | 628.822 | 25,444 | 218.9 | 9.14 |
| 16 | Independent | 0.593 / 1.289 / 2.840 | 752.851 | 21,253 | 257.0 | 9.14 |
| 16 | Selective | 0.566 / 0.920 / 2.256 | 635.252 | 25,187 | 200.2 | 9.16 |
| 16 | Sqlite | 0.472 / 1.336 / 2.363 | 11539.713 | 1,387 | 601.2 | 9.62 |

The table covers mixed writes with immediate reads. Against the
same-binary shared control, selective won the paired write median in
five of five eight-client rounds and four of five 16-client rounds.
The median paired improvement was 3.7 µs at eight and 28.7 µs at
16. At 16, the pooled p99 fell 9.9% and aggregate CPU fell 8.6%,
while the overall window increased 1.0% in the median of the
absolute windows. The published control finished that window
2.7% sooner than selective. At three clients, selective's p99
was 2.249 ms versus 2.038 ms for the published control. Tracing
confirmed that selective never used its dedicated futex at three
clients. That difference is unresolved run or build variation.

SQLite's mixed write median remained 94 µs lower at 16 clients
and 13 µs lower at eight. The three-client pooled result favored
selective by 57 µs, with three wins in five paired rounds. Prior
rotations have reversed that ranking. [All cells](summary.json)
include the batch, single-request, read percentiles, paired deltas
and per-client medians. The candidate is experimental. Redis and
LMDB results are in the [matched stable-competitor report](../2026-11-29-preallocated-ready-wake/README.md).

## Path verification

Nine separate traces verified 2,592 exact pairs on reopen.
They found 0, 205 and 247 dedicated waits in selective mode with
three, eight and 16 clients. The corresponding shared counts were
all zero, and the always-independent control used 65, 246 and 505.
The trace counts establish path selection. Timed results above were
collected without tracing. The [raw archive](raw-results.tar.gz)
includes both overlays, the generator, controllers and raw cases.

To reproduce, apply the archived selective generator to the earlier
[independent wait overlay](../2026-11-29-kv-independent-completion/README.md)
at the same revision, `9e9ee0c5`, then format the changed Rust source.
Build with the pinned SQLite amalgamation and run on a disposable
fixture. The bench entry point is `durable_kv_write_bench`.

# Compact chunked `TableArena` for SQL hash joins

## Retention diagnosis

In the prior fixture ([2026-11-29-sql-join-layout](../2026-11-29-sql-join-layout/README.md)),
100 warm `reverse_join_group` executions on macOS reached ~315 MiB peak RSS on
the ordinary store and ~289–293 MiB on the checkpoint store even though live
Rust heap peaked near 12.8–13.9 MiB.

Two factors combined to cause this:

1. `TableArena` stored every column of each table (`stride = def.columns.len()`)
   as `SqlValue::Null` placeholders for unneeded columns, so `events` (50,000
   rows, 4 columns, 24 bytes per `SqlValue`) touched 4.58 MiB inside a `Vec`
   grown via `realloc` from 3.00 MiB to 6.00 MiB even though `reverse_join_group`
   only reads 2 columns (`kind`, `val`).
2. On macOS `libmalloc`, repeatedly doubling a `Vec` across the large threshold
   (`3 MiB -> 6 MiB` via `realloc`) allocates a fresh VM region per execution
   while `free()` pushes the released 6 MiB buffer into the 64-slot
   `large_entry_cache`, accumulating ~4.6 MiB of resident pages per query until
   the 64-entry cache saturates (~315 MiB). Running the unmodified baseline
   with `MallocLargeCache=0` dropped 100-sample ordinary RSS from 315.27 MiB to
   19.47 MiB; a standalone C probe (`probe_malloc2.c` in the raw archive)
   reproduces the exact 64x growth (`3 MiB -> 6 MiB` hits 394.34 MiB while
   chunked `24 x 256 KiB` stays at 9.67 MiB).

## Change

In `src/sql/join.rs`:

- `JoinPlan` retains only columns actually read from `TableArena` (`retained:
  Vec<Vec<usize>>`) and remaps arena-addressed `Slot`s (`late`, `step.on`,
  `step.access` keys, active `order`, and `projection`) to compact arena column
  indices, while keeping raw table column indices for `early` predicates,
  access column metadata, and `read_columns`.
- `TableArena` tracks `rows` explicitly (supporting zero retained columns
  without heap allocations or division by `stride`), addresses cells and
  move-outs uniformly through `cell` / `take_cell`, and stores rows in
  power-of-two row chunks capped at 96 KiB so no single allocation crosses the
  `libmalloc` large threshold or performs multi-megabyte `realloc` copies.

## Matched macOS results

Baseline is `97b07dbb`. Each full-fixture round rotated `baseline`, `candidate`,
and `sqlite` across 3 rounds (50,000 `events`, 64 `kinds`, 30 warm samples per
query per backend).

| Process | Baseline CPU | Candidate CPU | Baseline peak RSS | Candidate peak RSS |
| --- | ---: | ---: | ---: | ---: |
| macOS, both EMDA stores | 2.292 s | 2.209 s (-3.6%) | 291.62 MiB | 32.78 MiB (-88.8%) |

SQLite recorded 0.410 s CPU and 5.72 MiB peak RSS in the same rotated runs.

| Host | Store | Cache | Query | Baseline p50 / p95 (ms) | Candidate p50 / p95 (ms) | SQLite p50 / p95 (ms) | EMDA p50 change |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| mac | ordinary | warm | scan | 4.165 / 7.951 | 4.070 / 8.852 | 1.190 / 1.207 | -2.3% |
| mac | ordinary | warm | filter | 4.210 / 4.569 | 4.271 / 4.445 | 0.727 / 0.735 | +1.4% |
| mac | ordinary | warm | group | 5.054 / 5.199 | 5.065 / 5.244 | 3.270 / 3.300 | +0.2% |
| mac | ordinary | warm | join_group | 6.491 / 6.638 | 6.498 / 6.756 | 3.809 / 3.832 | +0.1% |
| mac | ordinary | warm | reverse_join_group | 5.797 / 5.983 | 5.561 / 5.769 | 3.817 / 3.848 | -4.1% |
| mac | checkpoint | warm | scan | 5.289 / 5.378 | 5.237 / 5.449 | 1.190 / 1.207 | -1.0% |
| mac | checkpoint | warm | filter | 5.505 / 5.664 | 5.513 / 5.682 | 0.727 / 0.735 | +0.1% |
| mac | checkpoint | warm | group | 6.329 / 6.463 | 6.317 / 6.497 | 3.270 / 3.300 | -0.2% |
| mac | checkpoint | warm | join_group | 8.133 / 8.276 | 8.144 / 8.384 | 3.809 / 3.832 | +0.1% |
| mac | checkpoint | warm | reverse_join_group | 7.347 / 9.332 | 7.194 / 7.367 | 3.817 / 3.848 | -2.1% |

## Repeated hash join RSS scaling and wide-column control

Separate processes running only `reverse_join_group` for 1, 10, 30, and 100
timed samples:

| Samples | Store | Baseline peak RSS | Candidate peak RSS | Change |
| ---: | --- | ---: | ---: | ---: |
| 1 | ordinary | 25.62 MiB | 17.61 MiB | -31.3% |
| 10 | ordinary | 67.19 MiB | 18.47 MiB | -72.5% |
| 30 | ordinary | 159.12 MiB | 18.58 MiB | -88.3% |
| 100 | ordinary | 315.30 MiB | 18.59 MiB | -94.1% |
| 1 | checkpoint | 40.84 MiB | 31.86 MiB | -22.0% |
| 10 | checkpoint | 82.45 MiB | 32.23 MiB | -60.9% |
| 30 | checkpoint | 174.30 MiB | 32.33 MiB | -81.5% |
| 100 | checkpoint | 289.09 MiB | 32.30 MiB | -88.8% |

With all four `events` columns retained (`wide-100.json`, 100 samples), chunking
still eliminates the RSS cliff:

| Store | Baseline peak RSS | Candidate peak RSS | Baseline p50 | Candidate p50 |
| --- | ---: | ---: | ---: | ---: |
| ordinary | 315.36 MiB | 18.45 MiB (-94.1%) | 6.885 ms | 6.977 ms |
| checkpoint | 289.22 MiB | 34.59 MiB (-88.0%) | 8.397 ms | 8.434 ms |

## Live Rust heap probe

Instrumented 100-sample `reverse_join_group` runs measured Rust global-allocator
live peaks:

- Ordinary store: median in-query live peak fell from 12.81 MiB (6.31 MiB
  above baseline live heap) to 9.16 MiB (2.65 MiB above baseline, -58.0% query
  peak delta), with 0.80 MiB total `realloc` bytes per query.
- Checkpoint store: median in-query live peak fell from 13.94 MiB (11.04 MiB
  above baseline) to 10.25 MiB (7.34 MiB above baseline, -33.5% query peak
  delta); the remaining ~4.7 MiB live delta comes from `CheckpointStore`
  snapshot read state outside `TableArena`.

The [raw evidence](raw-results.tar.gz) contains the rotated JSONL trials, RSS
scaling runs, wide-column stress runs, allocator logs, `probe_malloc2.c`, and
`summarize.py` (`python3 summarize.py .` after extraction).

## Independent verification

The same macOS host rebuilt both join paths against the baseline binary and
the candidate at `0553440c`. Each process timed 100 verified hash joins
against the same 50,000-event fixture.

| Store | Variant | Peak RSS (MiB) | p50 (ms) | p95 (ms) |
| --- | --- | ---: | ---: | ---: |
| ordinary | baseline | 315.22 | 5.929 | 8.267 |
| ordinary | candidate | 18.47 | 5.647 | 6.886 |
| checkpoint | baseline | 288.98 | 7.375 | 7.750 |
| checkpoint | candidate | 32.00 | 7.161 | 7.446 |

On Raspberry Pi 5 with NVMe ext4, three rotated rounds verified 4,500
recorded query timings across both cache conditions and SQLite. Median
process CPU fell from 17.566 to 17.213 s. Peak RSS fell from 25.41 to
20.70 MiB. The reverse hash join improved 11.1–11.4% at the median.
Checkpoint forward-join medians rose up to 3.1%. SQLite led every matched
query median. Every timed cold read issued storage I/O, and its warm
control issued none.

| Host | Store | Cache | Query | Baseline p50 / p95 (ms) | Candidate p50 / p95 (ms) | SQLite p50 / p95 (ms) | EMDA p50 change |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| pi | ordinary | cold | scan | 19.657 / 20.962 | 19.642 / 19.797 | 6.348 / 6.491 | -0.1% |
| pi | ordinary | cold | filter | 21.047 / 23.952 | 21.036 / 23.580 | 3.607 / 3.713 | -0.1% |
| pi | ordinary | cold | group | 23.727 / 24.003 | 23.657 / 27.985 | 15.176 / 16.926 | -0.3% |
| pi | ordinary | cold | join_group | 32.335 / 36.402 | 32.284 / 35.942 | 17.304 / 18.872 | -0.2% |
| pi | ordinary | cold | reverse_join_group | 32.321 / 36.841 | 28.644 / 33.342 | 17.228 / 17.314 | -11.4% |
| pi | ordinary | warm | scan | 18.552 / 19.365 | 18.572 / 18.753 | 5.768 / 5.859 | +0.1% |
| pi | ordinary | warm | filter | 19.862 / 21.849 | 20.010 / 21.849 | 2.943 / 3.002 | +0.7% |
| pi | ordinary | warm | group | 22.617 / 22.882 | 22.477 / 25.840 | 14.518 / 15.936 | -0.6% |
| pi | ordinary | warm | join_group | 31.356 / 34.461 | 31.454 / 34.072 | 16.516 / 17.794 | +0.3% |
| pi | ordinary | warm | reverse_join_group | 31.173 / 34.960 | 27.695 / 31.507 | 16.487 / 16.613 | -11.2% |
| pi | checkpoint | cold | scan | 24.647 / 24.954 | 25.192 / 28.495 | 6.348 / 6.491 | +2.2% |
| pi | checkpoint | cold | filter | 25.729 / 29.107 | 26.462 / 26.809 | 3.607 / 3.713 | +2.9% |
| pi | checkpoint | cold | group | 28.288 / 32.646 | 28.785 / 33.352 | 15.176 / 16.926 | +1.8% |
| pi | checkpoint | cold | join_group | 36.958 / 40.594 | 38.075 / 42.451 | 17.304 / 18.872 | +3.0% |
| pi | checkpoint | cold | reverse_join_group | 38.657 / 44.191 | 34.382 / 37.450 | 17.228 / 17.314 | -11.1% |
| pi | checkpoint | warm | scan | 23.612 / 23.864 | 24.149 / 26.652 | 5.768 / 5.859 | +2.3% |
| pi | checkpoint | warm | filter | 24.675 / 26.981 | 25.426 / 25.601 | 2.943 / 3.002 | +3.0% |
| pi | checkpoint | warm | group | 27.151 / 30.624 | 27.752 / 30.943 | 14.518 / 15.936 | +2.2% |
| pi | checkpoint | warm | join_group | 36.007 / 37.927 | 37.111 / 40.524 | 16.516 / 17.794 | +3.1% |
| pi | checkpoint | warm | reverse_join_group | 37.630 / 42.259 | 33.357 / 36.840 | 16.487 / 16.613 | -11.4% |

All 49 targeted tests passed independently. Rust 1.85.0 formatting and
warnings-denied Clippy passed on all targets after the integer-key shift
parentheses were added in a separate commit.

The [verification archive](verification.tar.gz) contains the raw timing
and validation logs. After extraction, run `python3 verify-mac.py .` for
the independent macOS table and `python3 summarize.py .` for the full
macOS and Pi comparison.

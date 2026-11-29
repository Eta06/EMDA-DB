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

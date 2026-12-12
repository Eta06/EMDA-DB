# Embedded single-reader measurement at one million keys

All engines run **inside the same Rust benchmark executable** in separate
processes. There is no network, TLS, Python workload generator or
server process in the timed group. Compare the [server and driver
workload](../2026-12-12-kv-4k) separately. The [raw data](reads.jsonl)
include the absolute counters before open, after open and after each pass.

## Findings

- At 256 MiB, ordinary EMDA had the lowest repeated GET latency and the
  largest resident footprint. Its full in-memory index added about 59 MiB
  of anonymous memory including allocator overhead. The 64 MiB series
  only covers the economy profile and SQLite.
- At 64 MiB, default economy reached 2.4–2.5k repeated reads/s versus
  4.1–4.5k for SQLite. Economy also used more anonymous memory. Two
  runs on a shared host cannot establish a tail latency ranking.
- The low cache overrides in this baseline took effect **after** the
  quota calculation had populated the default cache. Even the zero-cache
  run retained 7.62 MiB of extra anonymous memory. These rows measure
  the cost of shrinking an already populated cache.

## Measurement

Atlas Linux x86-64. Generate the three fixtures once without a memory cap.
Insert one million deterministic permuted 16-byte keys and 64-byte values
in batches of 1,000. SQLite 3.49.1 uses WITHOUT ROWID and WAL FULL
with a checkpoint before close. Ordinary EMDA replays the log. Economy
EMDA opens a managed, non-inline base with no runs, sets a 4 GiB quota
and reclaim reserve, and starts its maintenance worker. This is read-only
traffic after setup.

Each process has two CPUs and no swap. The driver requests eviction of
just the target files before each open. Open time and its physical reads
are in the raw data. EMDA reads and verifies its log during open, whereas
SQLite can defer page reads until the first lookup. Comparing only the
first pass ignores this substantial difference. The two passes use the
same 20,000 uniform samples with replacement. A wrong or missing value
stops the run. Repeating the series in a fresh process reverses engine
order. All 560,000 sampled responses matched. An empty SQLite table
failed the check at the first sampled key. The checks do not cover all
one million values.

Times use nearest rank. GET/s includes checking the returned bytes.
CPU (10 ms ticks) and physical read traffic cover both passes excluding
open. RSS is the process resident set after the second pass. Δ anon
subtracts the pre-open anonymous KiB from the post-repeat anonymous KiB
in /proc/self/smaps_rollup. The benchmark touches its timing buffer
before taking the baseline. Deltas still include the allocator, worker
threads and driver overhead. The cgroup peak also includes file cache.
Parentheses show cache overrides in MiB. The default cache is 8 MiB.

| MiB | Engine | First p50 / p99 µs | Repeat p50 / p99 µs | Repeat GET/s | Δ anon MiB | RSS MiB | Cgroup peak MiB | Read MiB | CPU ms |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 256 | store | 1.76 / 2.94 | 1.75 / 3.27 | 412,470 | 58.88 | 62.50 | 156.43 | 0.0 | 100 |
| 256 | sqlite | 124.68 / 437.23 | 5.26 / 14.32 | 176,012 | 2.12 | 6.66 | 71.14 | 67.7 | 670 |
| 256 | economy | 34.59 / 60.02 | 34.70 / 61.66 | 30,591 | 8.56 | 12.38 | 138.80 | 0.0 | 1280 |
| 256 | economy | 35.30 / 65.84 | 35.15 / 67.17 | 30,059 | 8.55 | 12.32 | 138.98 | 0.0 | 1320 |
| 256 | sqlite | 131.73 / 610.06 | 5.59 / 13.58 | 164,099 | 2.12 | 6.54 | 71.15 | 67.7 | 620 |
| 256 | store | 1.83 / 3.34 | 1.94 / 3.22 | 387,956 | 58.88 | 62.58 | 156.66 | 0.0 | 90 |
| 64 | economy | 463.62 / 2073.71 | 451.00 / 1238.01 | 2,436 | 8.55 | 12.32 | 64.00 | 142.8 | 2440 |
| 64 | sqlite | 177.70 / 1001.62 | 100.21 / 1352.74 | 4,116 | 2.12 | 6.59 | 64.00 | 153.0 | 1500 |
| 64 | economy (1) | 459.19 / 1056.06 | 457.06 / 1353.35 | 2,346 | 7.62 | 11.55 | 64.00 | 143.5 | 2650 |
| 64 | economy (0) | 458.18 / 1150.93 | 452.67 / 2222.37 | 2,328 | 7.62 | 11.60 | 64.00 | 140.5 | 2540 |
| 64 | economy (0) | 452.06 / 897.36 | 466.80 / 952.52 | 2,441 | 7.62 | 11.60 | 64.00 | 143.4 | 2540 |
| 64 | economy (1) | 479.12 / 1446.11 | 450.43 / 857.15 | 2,573 | 7.62 | 11.45 | 64.00 | 140.9 | 2730 |
| 64 | sqlite | 287.25 / 1025.11 | 85.25 / 735.62 | 4,459 | 2.12 | 6.61 | 64.00 | 152.9 | 1280 |
| 64 | economy | 403.39 / 1535.65 | 397.87 / 1537.58 | 2,506 | 8.55 | 12.36 | 64.00 | 143.0 | 2350 |

## Reproduce

Use engine code at `0a8d7986` and the `read-base` benchmark in this report's
revision. Rust 1.100.0 container image
`rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
Build with `cargo build --release --locked --example economy_index_bench`.
Copy the executable and [run.py](run.py) into a fresh Linux directory
and run `python3 run.py >reads.jsonl`. The driver pins the runtime image,
creates private fixtures, and refuses to reuse an existing fixtures
directory. Keep the directory for the paired maintenance test.
[report.py](report.py) checks the run order and prints the table.

## Paired maintenance test

The quota scan now reads and verifies one block at a time without filling
the point cache. Open anonymous memory below is the absolute process
counter. At the default limit the cache fills during point reads and
final RSS converges. With a 1 MiB limit the process retained about 6 MiB
less even after the repeat. This does not cap filesystem cache or total
container memory. All 480,000 sampled values matched with no OOM events.

The shared host ran faster in this series even for the unchanged binary.
Compare only within this table. Two pairs per setting cannot settle the
latency tradeoff. Repeated full maintenance can incur extra reads and
hashing when blocks would otherwise have been cached.

| Cache MiB | Build | Open anon MiB | Final RSS MiB | Repeat GET/s | Repeat p99 µs |
|---:|---|---:|---:|---:|---:|
| 8 | baseline | 8.82 | 12.39 | 3,853 | 749 |
| 8 | candidate | 0.84 | 12.28 | 3,673 | 1240 |
| 8 | candidate | 0.84 | 12.29 | 4,152 | 734 |
| 8 | baseline | 8.82 | 12.38 | 3,768 | 781 |
| 1 | baseline | 8.82 | 11.39 | 3,767 | 815 |
| 1 | candidate | 0.84 | 5.21 | 3,750 | 1268 |
| 1 | candidate | 0.84 | 5.22 | 4,450 | 673 |
| 1 | baseline | 8.82 | 11.35 | 4,263 | 666 |
| 0 | baseline | 7.94 | 11.45 | 3,645 | 795 |
| 0 | candidate | 0.84 | 4.28 | 3,989 | 878 |
| 0 | candidate | 0.84 | 4.26 | 4,589 | 672 |
| 0 | baseline | 7.95 | 11.44 | 4,136 | 704 |

Keep the first build as `baseline`. Apply only the engine patch
`git show b9f9c0c5 -- src | git apply` to the same baseline sources.
Build as above and save the new executable as `candidate`. In the same
directory as the original fixtures and both executables, run
`python3 maintenance.py >maintenance.jsonl` with [maintenance.py](maintenance.py)
and [run.py](run.py). Check both reports with `python3 report.py`.
The [second series](maintenance.jsonl) records the binary hashes for each row.

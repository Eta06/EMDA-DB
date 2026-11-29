# Authenticated packed scans through the embedded SQL API

Source `cba062c7d36750f685ad5e54936dd62e873a88bf`. The same release example
runs ordinary EMDA, EMDA with the `packed-sql` feature activated for
`events`, and bundled SQLite 3.49.1. Each backend runs in its own process
in three rotated rounds, using a fresh fixture with 50,000 events and
64 kinds. Each query contributes 30 verified warm samples per round
after a separate warm-up. The Mac has an Apple M6 and macOS 27.0
(26A425). The Rust toolchain is 1.100.0.

| Query | Ordinary p50 / p95 (µs) | Packed p50 / p95 (µs) | SQLite p50 / p95 (µs) |
| --- | ---: | ---: | ---: |
| Scan | 2,069.499 / 4,573.750 | 875.958 / 1,197.917 | 1,196.521 / 1,250.917 |
| Filter | 1,629.062 / 1,741.666 | 402.375 / 446.458 | 703.375 / 743.458 |
| Group | 1,970.541 / 2,145.916 | 617.729 / 708.208 | 3,307.730 / 3,426.250 |
| Forward join | 2,678.520 / 2,939.625 | 2,686.333 / 6,584.334 | 3,878.604 / 4,040.750 |
| Reverse join | 2,440.812 / 2,599.958 | 2,446.292 / 2,628.125 | 3,879.562 / 3,975.167 |

The packed path leads SQLite on warm scan and filter medians in this
fixture by 26.8% and 42.8%, respectively. Each packed artifact occupied
157,418 bytes. Initial activation builds, authenticates and syncs the
artifact. Its three observations were 32.342, 37.166 and 33.488 ms.
Activation is measured separately from query latency. Both joins use
the canonical path. The forward join p95 is higher in the packed run
and needs a repeated control before attributing the difference.

Across processes, median CPU including seed, activation where used,
queries and verification was 0.655 s ordinary, 0.519 s packed and
0.416 s SQLite. Median peak RSS was 15.58 MiB ordinary, 15.70 MiB packed
and 5.80 MiB SQLite. This is a read-only warm-query comparison after
seeding. Cold storage, mixed traffic and server deployment require
separate measurements.

## Reproduction

Build with `cargo build --release --locked --features packed-sql --example sql_analytical_bench`.
Extract the [fixture, runner and raw samples](raw-results.tar.gz) into a
disposable directory. Run `python3 measure.py /absolute/path/to/sql_analytical_bench`
in that directory. The runner regenerates the case summaries and
`samples.json` with the binary hash, process CPU and peak RSS.

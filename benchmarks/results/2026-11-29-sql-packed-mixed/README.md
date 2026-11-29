# Durable SQL updates and packed projection rollover

Baseline `597b761151a1a9541c0831c1da3bc9c270b3c942` and candidate
`9abcf6f91c3f4e1722b3b93e6b07dae1b088fcb6` use the same release
benchmark and public SQL API. Each process starts with 50,000 events.
It commits a single prepared primary-key update and runs a prepared
`COUNT` and `SUM` filter, checking that exactly one row changed and
that the aggregate reflects the update. The 2,300 writes target
different keys. Each process reopens its store and verifies the last
aggregate again. Packed mode checks the artifact inode outside the
timing window and verifies that activating the file after reopen leaves
it byte-for-byte intact.

Ordinary EMDA and SQLite 3.49.1 run without a projection. SQLite is a
bundled in-process WAL build with synchronous FULL, fullfsync enabled
on macOS, its default automatic checkpoint interval, an 8 MiB cache,
and mmap disabled. On Linux all runs use ext4/NVMe in a disposable
directory on the Raspberry Pi 5. On macOS all runs use the Apple M6
host. The control matrix rotates ordinary, packed baseline and SQLite
over three independent rounds. A separate comparison rotates packed
baseline and candidate, with six detected publication samples each per
host. Query latency excludes correctness assertions and inode probes.

The new path repacks the prior checked blocks and a complete ordered
overlay of committed changes. It observes the same canonical transaction
range before using the rebuilt projection. Publication still validates
the query, syncs a staged file, atomically replaces the live artifact
and synchronizes the parent directory. When suffix inspection cannot
collect all changed keys and requests a rebuild, the engine reads the
canonical rows.

## Embedded write and filter controls

The table pools 6,900 verified pairs per backend and host. Pair latency is
the sum of each update and its following filter, including the packed
publication samples. CPU and peak RSS are medians across whole processes
and include seed, projection activation where used, and reopen.

| Host | Backend | Write p50 (ms) | Filter p50 (ms) | Pair p50 / p95 (ms) | CPU (s) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| macOS | Ordinary | 3.411 | 2.413 | 5.918 / 6.994 | 5.800 | 17.33 |
| macOS | Packed baseline | 3.296 | 1.157 | 4.125 / 5.983 | 3.403 | 18.45 |
| macOS | SQLite WAL/FULL | 3.306 | 2.385 | 5.605 / 6.259 | 5.157 | 5.98 |
| Pi NVMe | Ordinary | 1.197 | 9.579 | 10.783 / 12.318 | 22.676 | 17.69 |
| Pi NVMe | Packed baseline | 1.091 | 1.414 | 2.500 / 2.996 | 3.890 | 16.69 |
| Pi NVMe | SQLite WAL/FULL | 1.089 | 2.812 | 3.906 / 4.335 | 6.628 | 17.19 |

The matched control measures serial updates interleaved with reads,
with one client and open caches. Both engines verify the same result
after every commit and on reopen. Parallel readers, overlapping clients,
server network time, and physical power interruption are outside this
fixture. Packed publication is still synchronous.

## Paired packed rollover comparison

Each three-round comparison alternates execution order. Both modes
publish at writes 1,025 and 2,050 and then verify the remaining 250
commits after reattaching the artifact. Steady-state pair statistics
exclude those two publication samples per run.

| Host | Packed mode | Publication filter median (ms) | Six publication filters (ms) | Steady pair p50 / p95 (ms) | CPU (s) | Peak RSS (MiB) |
| --- | --- | ---: | --- | ---: | ---: | ---: |
| macOS | Before | 25.842 | 25.332, 26.352, 27.353, 32.617, 24.258, 24.221 | 5.041 / 6.063 | 3.994 | 18.59 |
| macOS | After | 16.541 | 14.544, 17.572, 15.288, 19.602, 16.365, 16.716 | 4.994 / 6.023 | 3.964 | 18.58 |
| Pi NVMe | Before | 18.245 | 17.748, 20.207, 17.330, 25.380, 18.319, 18.171 | 2.505 / 3.043 | 3.933 | 16.69 |
| Pi NVMe | After | 7.485 | 7.460, 7.217, 7.509, 11.508, 7.372, 7.536 | 2.533 / 3.057 | 3.973 | 16.19 |

The publication-filter median fell 36.0% on macOS and 59.0% on the Pi.
The Pi steady-state pair median increased 1.1% and process CPU increased
1.0%. The macOS steady-state pair median decreased 0.9%. A separate
macOS stack sample showed the commit path waiting in `F_FULLFSYNC` and
the refresh path rebuilding the ordered update map. Sampling ran
outside the timing matrix.

Nine packed tests passed, including an ordered insert/delete rollover,
authenticated reopen, publication interruption and refusal to create a
plaintext projection for an encrypted store. The server binary and TLS
service suites, SQL aggregate and SQLite differential suites, Clippy,
formatting and the Rust 1.85 example check passed locally.

## Reproduction

Build the [release example](../../../examples/sql_packed_mixed_bench.rs)
at the two revisions with
`cargo build --release --locked --features packed-sql --example sql_packed_mixed_bench`.
Copy each resulting binary to a separate path before rebuilding.
Extract the [runners, samples and profile](raw-results.tar.gz).
Run `python3 measure.py /path/to/baseline` for the control matrix and
`python3 compare.py /path/to/baseline /path/to/candidate ./paired`
for the packed comparison. On the Pi, run both with taskset CPUs 0 and 1
and a disposable TMPDIR on the ext4 NVMe volume.

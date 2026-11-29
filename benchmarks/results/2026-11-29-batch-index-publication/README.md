# Allocation cost of preparing an atomic batch for publication

The ordinary store used to decode a DB02 batch into a temporary list and then
build the index updates from that list. The batch parser now visits each
validated child and fills the final update list directly. The list stays
private until the entire payload is validated. The log append, witness
synchronization and publication order remain the same.

Four alternating pairs used baseline `bc54e9f8` and the matching source
patch, with release binaries built separately. The direct store probe ran
on Apple M6 with macOS 27.0 and APFS, and Raspberry Pi 5 with NVMe and
ext4. It built the input buffers ahead of time, then called
`Store::write_batch` with disjoint keys and verified every value after
reopen. Allocation counters count calls and bytes requested through
`alloc`, `alloc_zeroed` and `realloc` during the writes. The bytes are
cumulative requests to the system allocator, including new sizes for
reallocations. Whole-process resident memory is sampled separately.

The embedded SQL workload ran on macOS with the original prepared-insert
driver and the normal allocator. It covered one request, 1,000 separate
durable one-row commits, and one atomic 1,000-row transaction with one and
three concurrent clients. Every result was checked after reopening.

All figures are medians. Arrows read baseline → candidate.

| Host | Clients | Requests × rows per client | Allocator KiB requested | Allocator calls | Elapsed ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| macOS | 1 | 200 × 1 | 181.7 → 141.0 | 2,243.0 → 2,043.0 | 729.78 → 724.01 |
| macOS | 1 | 8 × 1,000 | 2,972.1 → 2,202.8 | 18,807.0 → 18,735.0 | 37.64 → 39.08 |
| macOS | 3 | 200 × 1 | 458.5 → 334.8 | 6,311.0 → 5,700.5 | 1,056.31 → 1,163.18 |
| macOS | 3 | 8 × 1,000 | 8,913.2 → 6,607.7 | 56,415.0 → 56,204.5 | 74.77 → 62.73 |
| Pi 5 | 1 | 200 × 1 | 178.1 → 137.5 | 2,236.0 → 2,036.0 | 225.84 → 211.24 |
| Pi 5 | 1 | 8 × 1,000 | 2,971.6 → 2,202.3 | 18,800.0 → 18,728.0 | 17.18 → 16.59 |
| Pi 5 | 3 | 200 × 1 | 439.8 → 322.5 | 6,087.5 → 5,501.5 | 376.58 → 376.16 |
| Pi 5 | 3 | 8 × 1,000 | 8,911.9 → 6,605.9 | 56,386.0 → 56,174.0 | 39.73 → 38.43 |

The 1,000-row probe requested approximately 26% fewer allocator bytes
on both hosts. In separately traced ext4 runs of 200 one-row batches,
both versions issued 215 `fsync` calls including setup and reopen.

## Embedded SQL writes on macOS

Peak RSS and CPU include setup, writes, reopen and verification. Wall
time covers the writes. The p95 pools all individual request timings
for the 1,000-request cases.

| Clients | Requests × rows per client | Wall ms | p95 request ms | Peak RSS MiB | CPU seconds |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 × 1 | 3.67 → 3.81 | — | 4.11 → 4.04 | 0.000 → 0.000 |
| 1 | 1,000 × 1 | 3,537.88 → 3,615.30 | 4.114 → 4.280 | 4.82 → 4.78 | 0.200 → 0.190 |
| 1 | 1 × 1,000 | 7.28 → 8.66 | — | 5.28 → 5.07 | 0.000 → 0.000 |
| 3 | 1 × 1 | 6.36 → 7.89 | — | 4.12 → 4.03 | 0.000 → 0.000 |
| 3 | 1,000 × 1 | 6,783.58 → 7,191.67 | 8.055 → 9.027 | 5.71 → 5.62 | 0.460 → 0.510 |
| 3 | 1 × 1,000 | 14.97 → 14.49 | — | 6.85 → 6.30 | 0.025 → 0.030 |

With three clients doing 1,000-row batches, median peak RSS went from
6.85 to 6.30 MiB. With three clients doing 1,000 separate commits,
median elapsed time rose 6.0% and p95 increased. Improving throughput
for separate commits still requires work on synchronization frequency
and scheduling. The matrix verified 588,832 values and rows after reopen.

The [raw archive](raw-results.tar.gz) includes the probe source, source
patch, hashes, per-run timings, acknowledgements verified after reopen,
macOS resource output, and independent Raspberry Pi sync traces. To
reproduce the probe, copy its source to
`examples/emda_batch_alloc_probe.rs` in each checkout and build with
`cargo build --release --locked --example emda_batch_alloc_probe`.
Build `durable_sql_write_bench` in both checkouts for the SQL comparison.
Run the commands in the archive against independent binaries, with
temporary stores on the same filesystem.

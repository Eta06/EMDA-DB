# Skip unused scalar decoding during packed SQL scans

The baseline was the locked `v0.3.1` tag (`e90e75dc`). The
candidate passes the SQL planner's required-column mask into
the packed row visitor for aggregate scans. The tested candidate
landed at `0f9d78d8`. Authentication, the CRC and the format
checks still cover every block column. The primary key is always
decoded so update merging preserves key order. Full projections
and rebuilds use the contiguous decoder.

## Matched benchmark

The release example loaded 25,000 rows into a fresh ordinary
Store, enabled the packed projection, and prepared a query.
The selective query counted rows with a boolean filter and
summed an integer column. The wide table had 21 more integer
columns. The wide control used every column. The selective
second phase added 32 durable updates. The wide control's
second phase measured another warm window without writes.
Every response matched independently computed integers and each
case verified the expected result after close, reopen and attach.

Three rounds alternated baseline and candidate order on each
host. Each pair pools 120 samples per phase. The Pi binaries
ran natively on CPUs 0–1 with NVMe ext4. The Mac ran natively
on APFS. The timed windows exclude fixture setup and reopen.

| Host | Query | Baseline warm p50 / p95 (ms) | Candidate warm p50 / p95 (ms) | Baseline second p50 / p95 (ms) | Candidate second p50 / p95 (ms) |
| --- | --- | ---: | ---: | ---: | ---: |
| macOS | 24 columns, selective | 0.918 / 1.201 | 0.346 / 0.439 | 0.904 / 1.216 | 0.540 / 0.707 |
| macOS | 3 columns, selective | 0.338 / 0.426 | 0.332 / 0.397 | 0.389 / 0.566 | 0.310 / 0.429 |
| macOS | 24 columns, all | 1.642 / 2.600 | 1.634 / 2.533 | 1.524 / 1.585 | 1.512 / 1.582 |
| Pi 5 | 24 columns, selective | 3.203 / 3.239 | 0.871 / 0.925 | 3.034 / 3.117 | 0.906 / 0.933 |
| Pi 5 | 3 columns, selective | 0.626 / 0.632 | 0.635 / 0.668 | 0.668 / 0.677 | 0.682 / 0.699 |
| Pi 5 | 24 columns, all | 8.350 / 11.183 | 8.012 / 8.543 | 8.339 / 8.508 | 8.022 / 8.955 |

On the Pi, the wide selective median fell by 72.8% in the warm
window and 70.1% after 32 writes. The 3-column median rose by
1.4% and 2.1%, respectively. The wide full-column median fell in
both warm windows and its second-window p95 rose.

The candidate changes per-row decoding work. Its scans still
read and verify the same packed blocks. These measurements cover
CPU and latency in a warm analytical fixture. The macOS raw
results include whole-process CPU and peak RSS. Physical power
interruption and larger cold scans require separate measurements.

## Verification and reproduction

Mac verification passed 99 targeted tests, including 32 TLS service
tests. Formatting, all-target warnings-denied Clippy with the server
and packed features, and a Rust 1.85 build check passed. On the Pi,
all 16 focused optimized tests passed. The regression checks compare
projected aggregates with ordinary reads across insert, update, and
delete. They also check that corruption in an unused column rejects
the block before any row is visited.

The [raw archive](raw-results.tar.gz) includes the Rust fixture,
paired timing results, and the aggregation script. Copy the Rust
fixture to `examples/packed_column_reads.rs` in the baseline and
candidate checkouts and build with the following command.

```sh
cargo build --locked --release --features packed-sql --example packed_column_reads
```

Use `24 selective`, `3 selective`, or `24 all` as arguments, with a
disposable `TMPDIR` on the filesystem under test. The
[summary](summary.json) contains the pooled latencies and Mac
whole-process resource measurements. The archived patch identifies
the exact candidate source differences from the tagged baseline.

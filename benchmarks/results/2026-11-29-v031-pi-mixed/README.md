# EMDA-DB 0.3.1 on Raspberry Pi 5 NVMe

The source tag `v0.3.1` resolves to `e90e75dc`. The benchmark
and service tests use a locked optimized build from that tag.
Compilation and Rust tests ran in a Bookworm container on the Pi.
The embedded performance probe ran as a native host process on
CPUs 0 and 1 with ext4 fixtures on the Pi's NVMe volume.

## Matched durable write and filter workload

Each process creates 50,000 rows, applies 2,300 durable
single-row primary-key updates, and checks the prepared filter
after each update. Reopen verifies the final result. Three fresh
fixtures per mode rotate the order of ordinary EMDA, opt-in
packed EMDA, and bundled SQLite 3.49.1 with WAL and synchronous
FULL. This repeats the [earlier embedded fixture](../2026-11-29-sql-packed-mixed/README.md).
The paired latency sums that update and its following
filter. Activation, recovery and independent checks are
recorded separately.

| Mode | Write p50 | Filter p50 | Pair p50 / p95 / p99 | CPU | Peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary EMDA | 1.201 ms | 9.590 ms | 10.793 / 12.436 / 16.327 ms | 22.76 s | 17.80 MiB |
| Packed EMDA | 1.081 ms | 1.368 ms | 2.456 / 2.920 / 5.273 ms | 3.76 s | 16.80 MiB |
| SQLite WAL/FULL | 1.098 ms | 2.795 ms | 3.895 / 4.307 / 7.365 ms | 6.62 s | 17.30 MiB |

Pair latency pools all 6,900 samples per mode. CPU and RSS are
medians across the three whole processes and include setup
and reopen. Packed EMDA's pair p50 and p95 were 36.9% and 32.2%
lower than SQLite's in this fixture. Packed activation took
32.38–33.26 ms, and its six synchronous rollover filters took
7.18–7.57 ms. SQLite's corresponding filter samples were
2.79–2.89 ms. Ordinary EMDA remained slower for these filters.
The benchmark exercises the embedded API with one client and a
warm database. TLS concurrency and physical power interruption
require separate evidence.

## Native ARM verification

The Pi also passed 83 Rust tests for the tagged service,
encrypted backups, SQL transactions and packed handling.
These include the primary-key range regression, packed
replacement errors, crash recovery at process boundaries,
hybrid TLS authorization and restart checks.

The [raw archive](raw-results.tar.gz) contains the runner,
9 cases with verified timings, platform details, and the
native test transcript. Build using
`cargo build --release --locked --features server,packed-sql --example sql_packed_mixed_bench`.
Run the archived script with the binary path and set `TMPDIR`
to a disposable directory on the drive under test.

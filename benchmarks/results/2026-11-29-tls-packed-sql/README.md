# Authenticated packed scans over hybrid TLS

Source `a8b3f554145cbcddda06746b0da3053b71ba6471`. Both modes run the
same locked release server build with the `server,packed-sql` features.
Each fresh fixture seeds 4,000 rows through TLS, closes the store, and
runs the offline preparation command. The packed mode adds the project
setting before opening the store. The canonical control uses the same
workload and leaves the artifact unattached. The read-only credential
can access the tested table.

The Python client connects over loopback using the default hybrid
TLS mode and validates the certificate. Each warm request runs a
parameterized aggregate with four rotating parameter sets and checks
the complete result against an independent calculation. Six rounds
alternate the server modes and rotate the one-client and three-client
cases. Each client issues 200 timed reads per case. CPU counts the
server process tree and RSS samples the end of each case. Startup time
includes normal server initialization plus any projection verification.
The test keeps the canonical snapshot stable after startup.

The TLS correctness test exercises project wake, offline preparation,
matching projected reads, dataset authorization, a block damaged after
attachment, canonical fallback after a write, and restart with the
damaged artifact. Packed library tests also cover deadline checks,
stale snapshots, and encrypted-store rejection. TLS, server, encrypted
backup and packed suites passed locally. Clippy, the no-packed server
build check and Rust 1.85 checks passed. Linux and macOS CI build the
packed TLS test.

| Clients | Canonical p50 / p95 (µs) | Packed p50 / p95 (µs) | Canonical → packed server CPU (µs/call) | Canonical → packed endpoint RSS (MiB) |
| --- | ---: | ---: | ---: | ---: |
| One | 599.395 / 746.000 | 431.355 / 589.291 | 338.133 → 218.887 | 8.406 → 8.383 |
| Three | 672.708 / 815.708 | 527.854 / 640.667 | 376.507 → 241.865 | 8.594 → 8.484 |

The Apple M6 macOS run verified 4,800 timed reads per mode.
Three-client p95 fell 21.5% and server CPU fell 35.8%. Per-request
CPU fell in every paired round for both client counts. The projection
occupied 12,679 bytes for this fixture. Median process startup was
11.605 ms canonical and 12.245 ms packed across six runs per mode.

This comparison measures warm reads against an attached, matching
projection. Following a write, the timed service path uses canonical
execution until a future activation verifies a projection for the
current snapshot. Linux timing and automatic server-side refresh under
writes are outside this result.

Build with `cargo build --release --locked --features server,packed-sql --bin emda-server`.
Extract the [runner and raw samples](raw-results.tar.gz). From the
repository root run
`PYTHONPATH=sdk/python:. python3.15 /path/to/measure.py target/release/emda-server /path/to/output`
with an existing empty output directory on macOS.

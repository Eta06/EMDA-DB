# Bounded packed SQL refresh after TLS writes

Baseline `f2b2979d7cb77c010be737efcf9f674e24134531` and candidate
`1c8604a20d53a3b9cd5f462e623ebc4f6fd03cf1` use locked release
server builds with the same `server,packed-sql` features. Both seed
4,000 rows, prepare the authenticated projection offline and start
with it configured.

Each process runs 200 pairs comprising one acknowledged primary-key
update and a read-only aggregate query over the same table. The update
uses a different key in each pair. A separate scoped reader verifies
every result over hybrid TLS, using four rotating parameter sets. The
runner checks that the projection is byte-for-byte identical before
and after the workload and verifies the final results again after a
server restart. Six paired trials alternate which binary runs first.

The baseline reverts to canonical reads after the first write. The
candidate reuses the attached projection with a complete verified
overlay, checks the deadline during log replay, and installs the
refreshed state only after read-set validation. The timed path publishes
no file. It uses a canonical read if refresh is contended or requires
a rebuild.

A packed library test verifies the 1,024-row overlay boundary, expiry
before refresh, canonical results after the bound is exceeded, and
the unchanged artifact. An end-to-end TLS test verifies live update
refresh, rejecting a corrupt block during projected execution, and
canonical fallback after schema change. The packed, server, TLS and
encrypted backup tests, Clippy and the Rust 1.85 server check passed.

| Metric | Baseline | Bounded refresh |
| --- | ---: | ---: |
| Write p50 / p95 (µs) | 4,807.146 / 5,418.292 | 4,605.625 / 5,473.125 |
| Read p50 / p95 (µs) | 1,295.999 / 1,628.959 | 1,084.292 / 1,382.333 |
| Pair p50 / p95 (µs) | 5,834.396 / 6,876.875 | 5,624.354 / 6,695.833 |
| Server CPU median (µs/pair) | 1,021.195 | 798.329 |
| Endpoint RSS median (MiB) | 8.836 | 9.125 |

The Apple M6 macOS run verified 1,200 pairs per build. The read p95
fell 15.1%, pair p95 fell 2.6%, and server CPU per pair fell 21.8%
using per-build medians. CPU fell in each paired round. The write p95
rose 1.0% and endpoint RSS rose 0.289 MiB. The projection was 12,679
bytes and stayed unchanged through all pairs and restarts.

This workload stays within the timed overlay bounds and issues each
read after the previous write is acknowledged. Concurrent writer
latency and automatic background rollover are outside this fixture.

## Reproduction

Build both revisions with
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
Extract the [runner and raw samples](raw-results.tar.gz). From the
repository root on macOS, run
`PYTHONPATH=sdk/python:. python3.15 /path/to/measure.py /path/to/baseline /path/to/candidate /path/to/output`
with an existing empty output directory.

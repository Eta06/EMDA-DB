# Durable SQL writes with one and three clients

Three rotated rounds on Apple M6, macOS 27.0 and APFS compared embedded
EMDA ordinary storage and bundled SQLite 3.49.1 with local PostgreSQL
19.0 and pgrust 0.4-beta (`20911cc`). The two servers used a private Unix
socket and serializable transactions with `fsync_writethrough`, `fsync`,
`synchronous_commit` and `full_page_writes` enabled. SQLite used WAL with
`synchronous=FULL`, `fullfsync=ON` and `checkpoint_fullfsync=ON`.

Clients wrote disjoint primary-key ranges in a table with two integers
and no secondary index. Each request got one durable acknowledgement.
The batch case issued 1,000 per-row inserts inside one transaction.
The PostgreSQL clients pipelined the batch but still sent each insert
as a separate statement, with pgbench preparing statements by script
position. The embedded engines reused a single prepared statement.
Each fixture closed and reopened the store or cleanly restarted its
server and verified every ID and value.

## Request p50 in milliseconds

| Clients | Work per client | EMDA | SQLite | PostgreSQL | pgrust |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | 1 single-row commit | 3.913 | 3.719 | 2.949 | 3.467 |
| 1 | 1,000 separate commits | 3.963 | 3.828 | 3.895 | 3.864 |
| 1 | 1 atomic 1,000-row batch | 8.289 | 3.647 | 20.991 | 32.746 |
| 3 | 1 single-row commit | 5.838 | 7.515 | 7.326 | 6.773 |
| 3 | 1,000 separate commits | 7.024 | 3.846 | 7.006 | 6.986 |
| 3 | 1 atomic 1,000-row batch | 13.530 | 8.313 | 30.491 | 39.873 |

Each one-request cell has three or nine samples. The 1,000-request cells
have 3,000 or 9,000 samples. With three clients each issuing 1,000 separate
commits, median time to finish all work was 7.007 s for EMDA, 10.498 s for
SQLite, 6.931 s for PostgreSQL and 6.899 s for pgrust. The lower SQLite
request median coexisted with a longer time to finish all three clients.

In a separate run the server clients used one prepared
`INSERT INTO ... SELECT ... FROM generate_series(...)`, with the same
commit and reopen verification. PostgreSQL's batch p50 was 4.953 ms with
one client and 9.052 ms with three. pgrust's was 5.240 ms and 9.311 ms.
This measures the servers' set-based path, since the primary table
measures a batch of individual inserts.

## Embedded process resource use

These medians come from macOS `/usr/bin/time -l`, including fixture
setup, measured requests, reopen and verification. CPU per commit divides
whole-process user plus system CPU by completed measured commits.

| Work | EMDA CPU per commit | SQLite CPU per commit | EMDA peak RSS | SQLite peak RSS |
| --- | ---: | ---: | ---: | ---: |
| 1 client, 1,000 separate commits | 0.190 ms | 0.190 ms | 4.67 MiB | 3.66 MiB |
| 3 clients, 1,000 separate commits each | 0.157 ms | 0.153 ms | 5.38 MiB | 3.95 MiB |
| 1 client, 1 atomic 1,000-row batch | Below timer resolution | Below timer resolution | 5.14 MiB | 3.55 MiB |
| 3 clients, 1 atomic 1,000-row batch each | 6.67 ms | Below timer resolution | 6.77 MiB | 3.78 MiB |

The server resource logs cover the cluster lifecycle and driver invocation.
They lack separate client CPU, server CPU and aggregate resident memory across
workers. Idle footprint, actual storage I/O and usage by project are future
measurements.

The [machine-readable summary](summary.json) includes p95, p99, elapsed
time, request and row throughput, and embedded process resource medians.
The [raw results](raw-results.tar.gz) include every individual request,
server-reported settings, executable hashes and resource logs.

Build the embedded driver with `cargo build --release --locked --example
durable_sql_write_bench`. Run it as
`target/release/examples/durable_sql_write_bench <emda|sqlite> <clients> <requests> <rows>`.
For the server driver, run `python3 -m scripts.benchmarks.durable_sql_write
<postgresql|pgrust> <server-bin-dir> <pg19-client-bin-dir> <empty-work-dir>`.
Use a new work directory for each round. Run with `--set-based-only` for
the separate SQL form.

# Client and server CPU for durable SQL writes

Three runs per case on Apple M6, macOS 27.0 and APFS. EMDA revision
`4bf5d950` used the Python SDK over loopback TCP with hybrid TLS and
one request per connection. PostgreSQL 19.0 and pgrust 0.4-beta
(`20911cc`) used pgbench and a private Unix socket with persistent
connections. All write cases verified the acknowledged rows after a
clean server restart.

CPU includes user and kernel time. The client window includes its
connection, protocol and request work. The server window brackets the
client run and includes the server's live processes and reaped workers.
The counter was checked against the known CPU usage of a child process
before and after reaping. Setup, separate storage snapshots and
reopen verification sit outside the CPU window. These paths have
different protocol and security costs.

The EMDA wire path accepts at most 64 rows per SQL insert. The 64-row
case sends one multi-row INSERT in each request. The PostgreSQL and
pgrust 1,000-row results cover pipelined per-row statements in one
transaction and one set-based INSERT. Embedded EMDA supports the
1,000-row atomic transaction in the [embedded workload matrix](../2026-11-29-durable-sql-writes/README.md).

## Median CPU milliseconds per client run

Each cell gives the total across all clients or the whole server tree.
The three-client rows represent three times as many operations as
the one-client rows.

| Workload | Clients | Client CPU | Server CPU |
| --- | ---: | ---: | ---: |
| EMDA, 1,000 authenticated status calls each | 1 | 201.36 | 349.18 |
| EMDA, 1,000 durable one-row commits each | 1 | 650.07 | 1,201.40 |
| EMDA, 1,000 authenticated status calls each | 3 | 672.27 | 1,189.41 |
| EMDA, 1,000 durable one-row commits each | 3 | 1,498.43 | 3,247.00 |
| PostgreSQL, 1,000 durable one-row commits each | 1 | 36.38 | 154.30 |
| PostgreSQL, 1,000 durable one-row commits each | 3 | 106.59 | 488.92 |
| pgrust, 1,000 durable one-row commits each | 1 | 37.98 | 238.41 |
| pgrust, 1,000 durable one-row commits each | 3 | 104.43 | 710.25 |
| EMDA, one 64-row atomic request | 1 | 0.42 | 0.92 |
| EMDA, one 64-row atomic request each | 3 | 1.40 | 3.06 |
| PostgreSQL, one 1,000-row atomic request, pipelined → set-based | 1 | 11.98 → 4.80 | 13.36 → 2.66 |
| pgrust, one 1,000-row atomic request, pipelined → set-based | 1 | 11.92 → 4.61 | 21.75 → 2.65 |

The authenticated status control measures CPU on the same TLS path
without SQL execution or durable writes. It also performs its own
authorization and response serialization. These totals do not isolate
handshake CPU by subtraction. The one-request client CPU for pgbench
includes process startup.

The sum of each live process's OS-reported physical footprint at
readiness was 1.47 MiB for EMDA, 25.33 MiB for PostgreSQL and 135.83 MiB
for pgrust's prepared-write runs. The archive also includes summed RSS
and process counts at each endpoint. Process sums can include shared
pages across children and are snapshots of these configured fixtures.
Peak memory over each request remains unmeasured.

The [raw output](raw-results.tar.gz) includes timing samples, startup and
endpoint resources, tool hashes, counter validation and wake smoke output.

## Running the drivers

Run the [durable SQL driver](../../../scripts/benchmarks/durable_sql_write.py)
with `--process-resources` on macOS. For EMDA, run
`PYTHONPATH=sdk/python python3 -m scripts.benchmarks.emda_sql_service_resources target/release/emda-server`
with a Python build that supports the SDK hybrid TLS group. Add
`--status-control` to measure authenticated status requests with no writes.

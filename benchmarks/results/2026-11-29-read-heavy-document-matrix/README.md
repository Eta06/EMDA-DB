# Indexed document reads during durable replacements

The fixture preloaded 500 small JSON documents on a Raspberry Pi 5 with
an NVMe drive formatted as ext4. Three or sixteen clients each replaced
their own document 300 times. Every replacement was followed by a
unique email lookup that checked the acknowledged value. The read-heavy
case added eight lookups of unchanged documents per replacement.
No client wrote another client's document. Each of three rotated rounds
per case ended by reopening or restarting the engine and checking all
500 primary records and index mappings.

EMDA ordinary and checkpoint storage run the engine from `45f934f2`
with the archived fixture changes. Both use synchronized witnessed
commits with the V3 witness. SQLite 3.49.1 uses WAL with
`synchronous=FULL`. MongoDB 9.0.8 uses one-node journaled acknowledgement
with `w=1, j=true`. PostgreSQL 19.0 uses synchronous commit, fsync and
full-page writes. Each query uses a unique email index.

EMDA and SQLite run in process on CPUs 0–1. The PyMongo 4.15.5 and
psycopg 3.3.7 clients run on those same CPUs and reach disposable local
servers on CPUs 2–3. Server latencies include the driver and loopback.
This fixture measures a small warm dataset and one storage device.

Latencies are pooled p50 and p95 in microseconds. Throughput is the
median of three runs and counts both operations. CPU is median total
process time for embedded engines, including setup and reopen. For
MongoDB and PostgreSQL, CPU is the median timed client and server
cgroup time, respectively. Peak RSS is the median embedded process
peak. Server peak RAM was unavailable on this Pi.

| Reads per replace | Clients | Engine | Replace p50 / p95 (µs) | Lookup p50 / p95 (µs) | Operations/s | CPU (ms) | Peak RSS (MiB) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 3 | EMDA ordinary | 2,164.42 / 2,353.62 | 14.29 / 24.70 | 3,192 | 69.6 | 4.25 |
| 1 | 3 | EMDA checkpoint | 3,293.45 / 3,847.06 | 20.35 / 47.98 | 1,739 | 109.8 | 4.95 |
| 1 | 3 | SQLite | 1,076.93 / 1,298.05 | 7.96 / 24.17 | 2,159 | 72.9 | 4.55 |
| 1 | 3 | MongoDB | 1,460.69 / 2,593.16 | 677.96 / 1,417.72 | 2,564 | 558.6 / 448.8 | — |
| 1 | 3 | PostgreSQL | 915.64 / 1,973.87 | 256.85 / 691.09 | 3,976 | 231.2 / 260.4 | — |
| 1 | 16 | EMDA ordinary | 2,563.42 / 4,098.45 | 14.55 / 36.26 | 11,616 | 320.3 | 6.02 |
| 1 | 16 | EMDA checkpoint | 11,239.03 / 46,139.98 | 24.11 / 46.48 | 1,756 | 593.6 | 8.77 |
| 1 | 16 | SQLite | 488.76 / 1,545.18 | 7.44 / 15.61 | 2,834 | 307.4 | 6.47 |
| 1 | 16 | MongoDB | 6,285.11 / 16,030.35 | 5,428.91 / 14,413.32 | 2,243 | 4,301.3 / 2,811.3 | — |
| 1 | 16 | PostgreSQL | 3,275.91 / 8,485.28 | 2,205.54 / 6,120.54 | 5,120 | 2,017.4 / 1,703.4 | — |
| 9 | 3 | EMDA ordinary | 2,247.66 / 4,114.71 | 9.17 / 26.95 | 12,445 | 177.4 | 5.00 |
| 9 | 3 | EMDA checkpoint | 3,311.09 / 3,770.43 | 10.74 / 23.43 | 8,418 | 189.5 | 5.42 |
| 9 | 3 | SQLite | 1,122.65 / 1,378.18 | 4.17 / 12.65 | 8,923 | 128.1 | 5.17 |
| 9 | 3 | MongoDB | 1,497.73 / 2,744.40 | 678.14 / 1,559.53 | 3,337 | 2,655.5 / 1,656.0 | — |
| 9 | 3 | PostgreSQL | 995.39 / 2,876.40 | 291.09 / 806.35 | 5,107 | 1,202.2 / 866.3 | — |
| 9 | 16 | EMDA ordinary | 2,638.36 / 4,238.08 | 8.74 / 15.83 | 52,866 | 663.5 | 9.69 |
| 9 | 16 | EMDA checkpoint | 15,501.03 / 51,720.34 | 11.02 / 25.46 | 8,321 | 1,091.2 | 10.53 |
| 9 | 16 | SQLite | 1,094.40 / 86,037.87 | 3.94 / 9.89 | 9,310 | 721.3 | 9.16 |
| 9 | 16 | MongoDB | 5,676.75 / 17,839.92 | 5,008.11 / 14,356.72 | 2,566 | 19,386.8 / 10,135.5 | — |
| 9 | 16 | PostgreSQL | 3,329.36 / 15,067.24 | 2,461.00 / 8,235.35 | 5,179 | 10,000.3 / 5,925.5 | — |

All 60 Pi runs verified 855,000 indexed lookups and 171,000 replacements
and checked 30,000 documents after reopening. At 16 clients in the
read-heavy fixture, ordinary EMDA led overall throughput at 52,866
operations/s. It used 8.0% less whole-process CPU and 0.53 MiB more peak
RSS than SQLite. SQLite had a lower median lookup and replacement
latency. The checkpoint store's 51.72 ms replacement p95 identifies
a gap in the durable write path. SQLite reported 3,191 retries across
the three 16-client read-heavy runs. Neither EMDA storage mode recorded
a retry in the matrix.

The macOS smoke run verified 3,456 lookups and 1,500 recovered documents
across both EMDA backends and SQLite. BSD `time` reported peaks of
4.70 MiB for ordinary, 5.78 MiB for checkpoint and 5.70 MiB for SQLite
in the short smoke runs. A separate 16-client macOS checkpoint run used
the V2 witness, verified 43,200 lookups and reopened every document.
Its two-second stack sample shows writer waits and log and witness
synchronization. The longer Mac diagnostic at 800 cycles per client
reached the default checkpoint suffix key limit while changing unique
index keys. The reported matrix uses 300 cycles per client.

The [raw archive](raw-results.tar.gz) includes both complete Pi reports,
the fixture patch, source hashes, macOS smoke outputs, and the macOS
checkpoint sample. Rerun each mix with the
[document contention runner](../../../scripts/document_contention_compare.py)
using the following options.

```sh
--clients 3,16 --rounds 3 --cycles 300 --documents 500 --reads-per-cycle 1
--clients 3,16 --rounds 3 --cycles 300 --documents 500 --reads-per-cycle 9
```

Use `--driver-cpus 0-1 --server-cpus 2-3 --servers mongo postgres
--mongo-image mongo:9.0.8 --postgres-image postgres:19.0-bookworm` for both
mixes on the Pi.

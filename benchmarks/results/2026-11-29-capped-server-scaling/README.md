# Capped SQL server scaling through 16 clients

Four paired macOS rounds compared the exclusive writer in `8d4e06f2` with
the quota-aware group commit in `e4b48aa8`. The binaries match the
[earlier group-commit comparison](../2026-11-29-quota-group-commit/README.md).
Each combination of workload, revision and client count used a fresh project
and dedicated worker. The test ran on Apple M6, macOS 27.0 and APFS with one
hybrid TLS connection per request. Both versions used P-256 certificates,
identical live-key and log caps, and the same admission settings for a given
client count.

Each client sent either 200 separate one-row commits or three 64-row atomic
inserts. Each run verified every ID and value after a clean restart.
Throughput uses the median elapsed time across paired runs and p95 pools
individual requests from those runs. Peak RSS is the operating system's
per-process high-water mark, including setup and the surrounding resource
probes. CPU measures the matched request window separately.

Arrows read exclusive writer → quota-aware group commit.

| Workload | Clients | Rows/s | p95 request ms | Server CPU ms | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Separate one-row commits | 1 | 219 → 226 | 6.00 → 6.00 | 101.5 → 94.3 | 7.39 → 7.52 |
| Separate one-row commits | 3 | 275 → 419 | 15.08 → 8.09 | 432.7 → 332.8 | 7.77 → 7.76 |
| Separate one-row commits | 8 | 276 → 1,154 | 88.14 → 8.36 | 1,303.3 → 574.3 | 9.69 → 8.33 |
| Separate one-row commits | 16 | 350 → 2,719 | 136.90 → 8.50 | 2,398.9 → 756.6 | 15.41 → 9.45 |
| 64-row atomic inserts | 1 | 16,050 → 15,320 | 5.14 → 5.16 | 0.9 → 0.9 | 7.14 → 7.22 |
| 64-row atomic inserts | 3 | 17,370 → 24,331 | 15.13 → 8.85 | 3.6 → 3.4 | 7.84 → 7.92 |
| 64-row atomic inserts | 8 | 19,237 → 66,201 | 48.89 → 9.07 | 11.0 → 11.7 | 9.38 → 9.16 |
| 64-row atomic inserts | 16 | 17,978 → 150,987 | 102.81 → 9.47 | 24.7 → 25.5 | 11.68 → 10.54 |

At 16 clients, the one-row workload sustained 2,719 durable commits/s.
Server CPU for the run fell 68% and peak worker RSS fell from 15.41 to
9.45 MiB. At one client, the 64-row workload lost about 5% throughput
in these four pairs. The balanced matrix verified 87,808 rows.

## Pressure above the comparison workload

Two additional pairs used 16 clients. With 300 one-row requests per
client, the exclusive writer returned 0 and 23 confirmed `limit`
responses out of 4,800 requests per run. Group commit accepted all
4,800 in both runs. Both revisions accepted all 128 requests per run
when each client made eight 64-row inserts. The driver verified exactly
the acknowledged rows and checked that refused rows were absent.

In a separate 9,600-request diagnostic, the lightly instrumented baseline
refused 3,490 writes. Every refusal was logged at the aggregate snapshot
key-count cap of 65,536. For example, one new view required 4,385 keys
while older reservations still covered 61,158 keys. The active-view and
key-byte caps had room. The current release binary accepted all 9,600
writes in the same workload, and all 9,600 rows survived restart. The
two binaries used the same project settings. The instrumented run
isolates the rejection cause and is excluded from the latency matrix.

## Connection control

A separate sampled run verified 16,000 authenticated status calls with
the current binary. The run used 16 clients and 34 connection slots.
A preceding attempt with 18 slots saw a TLS EOF during connection
setup. Use the call stacks to locate the TLS read path and per-connection
thread work. The stacks also include waiting threads and do not measure
CPU shares. The successful control consumed 2.55 seconds of server CPU
and 8.12 seconds of client CPU. It made no SQL commits.

The [raw archive](raw-results.tar.gz) contains the exact binary digests,
individual timings and resource snapshots, and the workload and summary
commands. The driver supports explicit client counts, a one-row commit
series and an atomic-insert series. The pressure runs record confirmed
`limit` responses and verify the absence of the rejected rows after
restart. They issue each request once.

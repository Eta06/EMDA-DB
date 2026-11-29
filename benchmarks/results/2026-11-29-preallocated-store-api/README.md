# Integrated preallocated Store on Linux

The explicit `Store::open_preallocated` API adds a checked physical
log ceiling and uses the ordinary Store's submitted-record quota and
group coordinator. The matched NVMe ext4 run closed two of the four
original mixed workload gaps. Its 16-client window was 0.601 seconds,
compared with 1.199 seconds for V3. SQLite still had the lowest write
median at three and 16 clients.

## Matched measurements

Three rotated rounds compared V3, the preallocated Store, SQLite 3.54.1,
LMDB 1.0.2 and Redis 8.12.0. The 135 cases covered one, three and
16 clients and verified 600,300 reopened keys and exact values.
The embedded Store initialized 2 MiB and used an 8 MiB per-open
ceiling. This reserve covered the measured fixtures. Growth and
quota rejection were exercised in the separate integration tests.
Durability settings and transport are in the
[version-pinned benchmark description](../2026-11-29-current-durable-kv/README.md).

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | Client CPU (s) | Client peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA V3 | 1.078 / 1.259 / 1.900 | 1.095 | 913 | 0.036 | 2.91 |
| 1 | EMDA preallocated | 0.466 / 0.489 / 0.500 | 0.471 | 2,122 | 0.039 | 3.14 |
| 1 | SQLite 3.54.1 | 1.094 / 1.205 / 1.278 | 1.002 | 998 | 0.041 | 4.27 |
| 1 | LMDB 1.0.2 | 1.024 / 1.234 / 2.178 | 1.124 | 889 | 0.191 | 18.11 |
| 1 | Redis 8.12.0 | 1.182 / 1.405 / 4.919 | 1.315 | 760 | 0.607 | 31.64 |
| 3 | EMDA V3 | 1.148 / 1.511 / 3.646 | 1.302 | 2,304 | 0.109 | 3.70 |
| 3 | EMDA preallocated | 0.546 / 0.679 / 1.540 | 0.578 | 5,188 | 0.086 | 3.91 |
| 3 | SQLite 3.54.1 | 0.465 / 1.158 / 1.229 | 2.202 | 1,362 | 0.095 | 4.95 |
| 3 | LMDB 1.0.2 | 3.107 / 6.362 / 9.240 | 3.262 | 920 | 0.353 | 18.81 |
| 3 | Redis 8.12.0 | 2.131 / 4.277 / 8.604 | 3.400 | 882 | 1.100 | 32.97 |
| 16 | EMDA V3 | 1.167 / 1.287 / 2.250 | 1.199 | 13,348 | 0.196 | 8.73 |
| 16 | EMDA preallocated | 0.582 / 0.942 / 1.514 | 0.601 | 26,619 | 0.209 | 9.17 |
| 16 | SQLite 3.54.1 | 0.467 / 1.146 / 1.576 | 10.332 | 1,549 | 0.672 | 9.62 |
| 16 | LMDB 1.0.2 | 16.362 / 34.676 / 47.085 | 17.010 | 941 | 1.451 | 25.22 |
| 16 | Redis 8.12.0 | 2.560 / 4.625 / 8.926 | 5.606 | 2,854 | 5.024 | 41.69 |

Client CPU and peak RSS cover setup, timing and reopen. The local TCP
Redis server ran on separate cores, used 0.720
seconds of cgroup CPU in the 16-client measurement window and peaked
at 26.50 MiB RSS. SQLite, LMDB and
EMDA used embedded calls. Latencies pool the individual observations.
The other columns report medians across the three runs.

The preallocated Store led completion in all nine cells and write p50
in seven, compared with the three competitors. On the mixed 16-client
cell it processed 9.33× as many keys per second as loopback Redis.
Its mixed write p50 was 0.546 ms versus 0.465 ms for SQLite at three
clients and 0.582 ms versus 0.467 ms at 16 clients. The three-client
mixed p99 was 1.540 ms versus 1.229 ms for SQLite. The preallocated
Store used about 7% more CPU time and 5% more peak RSS than V3 in
the 16-client mixed cell.

In the reserved fixture, the 16-client 1,000-key atomic batch window
dropped from 22.510 to 20.139 ms. Its three-client batch p99 increased
from 11.233 to 12.025 ms. Single-request windows for one, three and
16 clients fell from 1.121, 2.290 and 2.451 ms to 0.564, 1.092 and
1.362 ms. [Summary metrics](summary.json) include all individual
workload cells and resource counts. Data about growing during a
timed batch is in the [growth experiment](../2026-11-29-kv-growth-policy/README.md).

## Verification and reproduction

Linux warnings-denied all-target Clippy passed, along with 655 store
tests, eight atomic batch tests and four preallocated integration
tests. The four new cases cover concurrent admission at an exact
log ceiling, layout and reserved-capacity checks, backup and separate
compaction to V3, and rejection of a damaged pending batch after
successful complete-tail adoption. A macOS example build also passed.
The preallocated path is Linux-only. Its physical power-loss
qualification and large-volume scaling remain open.

Build the release example from this code revision. Run the
[benchmark command](../../../docs/BENCHMARKS.md#durable-kv-against-version-pinned-competitors)
with `--candidate-preallocated` and workloads `mixed batch single`.
The [raw archive](raw-results.tar.gz) includes the exact source
checksums, full matrix, command, and Linux and macOS logs.

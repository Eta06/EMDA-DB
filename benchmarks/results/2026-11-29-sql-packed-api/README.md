# Authenticated packed scans through the embedded SQL API

Source `cba062c7d36750f685ad5e54936dd62e873a88bf`. The same release example
runs ordinary EMDA, EMDA with the `packed-sql` feature activated for
`events`, and bundled SQLite 3.49.1. Each backend runs in its own process
in three rotated rounds, using a fresh fixture with 50,000 events and
64 kinds. Each query contributes 30 verified warm samples per round
after a separate warm-up. The Mac has an Apple M6 and macOS 27.0
(26A425). The Rust toolchain is 1.100.0.

| Query | Ordinary p50 / p95 (µs) | Packed p50 / p95 (µs) | SQLite p50 / p95 (µs) |
| --- | ---: | ---: | ---: |
| Scan | 2,069.499 / 4,573.750 | 875.958 / 1,197.917 | 1,196.521 / 1,250.917 |
| Filter | 1,629.062 / 1,741.666 | 402.375 / 446.458 | 703.375 / 743.458 |
| Group | 1,970.541 / 2,145.916 | 617.729 / 708.208 | 3,307.730 / 3,426.250 |
| Forward join | 2,678.520 / 2,939.625 | 2,686.333 / 6,584.334 | 3,878.604 / 4,040.750 |
| Reverse join | 2,440.812 / 2,599.958 | 2,446.292 / 2,628.125 | 3,879.562 / 3,975.167 |

The packed path leads SQLite on warm scan and filter medians in this
fixture by 26.8% and 42.8%, respectively. Each packed artifact occupied
157,418 bytes. Initial activation builds, authenticates and syncs the
artifact. Its three observations were 32.342, 37.166 and 33.488 ms.
Activation is measured separately from query latency. Both joins use
the canonical path. The forward join p95 is higher in the packed run
and needs a repeated control before attributing the difference.

Across processes, median CPU including seed, activation where used,
queries and verification was 0.655 s ordinary, 0.519 s packed and
0.416 s SQLite. Median peak RSS was 15.58 MiB ordinary, 15.70 MiB packed
and 5.80 MiB SQLite. This is a read-only warm-query comparison after
seeding. Cold storage, mixed traffic and server deployment require
separate measurements.

## Reproduction

Build with `cargo build --release --locked --features packed-sql --example sql_analytical_bench`.
Extract the [fixture, runner and raw samples](raw-results.tar.gz) into a
disposable directory. Run `python3 measure.py /absolute/path/to/sql_analytical_bench`
in that directory. The runner regenerates the case summaries and
`samples.json` with the binary hash, process CPU and peak RSS.

## Raspberry Pi 5 cold NVMe and warm comparison

Source `fc336998e2cced5c6c1466449916d8bb5327d616` adds physical-read
measurement to the same packed benchmark. Linux 6.12.47 aarch64 ran on
a Raspberry Pi 5 with a Samsung MZVLQ1T0HBLB NVMe SSD and ext4. Benchmark
processes were pinned to CPUs 0 and 1 on the shared host. The binary was
built with Rust 1.100.0 in the pinned rust:1-bookworm image. SQLite was
3.49.1 in process, with WAL, synchronous FULL, mmap disabled and an
8 MiB page cache.

The three rotated rounds contributed 90 cold and 90 warm observations
per case and backend. The benchmark evicts each process's own measured
files before the cold query. Packed mode evicts the projection and
canonical log. SQLite also releases its internal page cache. Every
cold sample recorded physical reads. Every paired warm sample recorded
zero. Each query's result matched the generated fixture.

| Query | Cache | Ordinary p50 / p95 (ms) | Packed p50 / p95 (ms) | SQLite p50 / p95 (ms) |
| --- | --- | ---: | ---: | ---: |
| Scan | Cold | 13.043 / 14.501 | 3.036 / 3.089 | 6.343 / 7.017 |
| Scan | Warm | 9.521 / 12.148 | 2.406 / 2.444 | 5.761 / 6.040 |
| Filter | Cold | 12.879 / 13.852 | 2.041 / 2.099 | 3.615 / 3.653 |
| Filter | Warm | 9.034 / 10.521 | 1.406 / 1.436 | 2.951 / 3.003 |
| Group | Cold | 13.252 / 14.832 | 3.506 / 3.647 | 15.173 / 15.469 |
| Group | Warm | 10.294 / 11.939 | 2.856 / 2.989 | 14.480 / 14.666 |
| Forward join | Cold | 15.681 / 17.947 | 16.007 / 18.553 | 17.292 / 17.504 |
| Forward join | Warm | 13.947 / 15.805 | 14.155 / 16.195 | 16.495 / 16.647 |
| Reverse join | Cold | 18.041 / 20.522 | 18.035 / 19.128 | 17.309 / 18.758 |
| Reverse join | Warm | 15.399 / 17.977 | 15.328 / 17.210 | 16.523 / 18.053 |

The packed cold scan and filter led SQLite by 52.1% and 43.6%
respectively at p50. Both read a median 192,512 bytes from storage,
against 5,480,448 bytes for ordinary and 692,224 bytes for SQLite.
Both joins still read 5,480,448 bytes in packed mode. The reverse
cold join had the highest median on the two EMDA paths. Packed
activation, including durable file publication, had a 26.422 ms
median and produced a 157,418-byte artifact.

A separate strace pair excluded activation and warm-up by retaining
syscalls after the first cache eviction. For a cold filter and its
warm repeat, ordinary EMDA issued 200 pread64 calls to records.log
for 10,932,970 bytes returned. Packed issued six calls to events.pack
for 313,676 bytes returned and two calls to records.log for 620 bytes
returned. SQLite issued 168 calls to its database file for 688,128
bytes returned. Syscall bytes for the pair include page-cache hits
and are distinct from physical-read counters for the cold sample.
Trace timings are excluded from the latency table.

Median CPU for the complete process, including seed, activation and
cold and warm queries, was 4.119 s ordinary, 2.693 s packed and
3.569 s SQLite. Median peak RSS was 15.52, 15.27 and 15.19 MiB,
respectively. These runs cover steady read-only embedded SQL after
activation. Mixed traffic and TLS service deployment remain open.

Extract the [Linux fixture, runner, trace and raw
samples](nvme-results.tar.gz) to reproduce the comparison. On an
ext4/NVMe filesystem run
`TMPDIR=/path/on/nvme taskset -c 0,1 python3 measure.py /absolute/path/to/sql_analytical_bench`.
For the separate syscall check use
`strace -y -e trace=fadvise64,pread64 -o filter.trace /absolute/path/to/sql_analytical_bench trace-workload.json --packed --compare-log-cache`.

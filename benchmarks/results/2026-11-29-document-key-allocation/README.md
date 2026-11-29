# Document key allocation

The candidate reserved space for complete collection, primary-document
and index keys. Indexed mutations reused the existing stack-backed
scratch buffer for short typed tuples and spilled longer tuples to the
heap. It preserved the stored encoding and key-size checks. A fixed-byte
test covered length delimiters and non-ASCII and NUL bytes.

## Allocation probe

The ordinary-store probe counted allocation and reallocation requests
inside 1,000 verified planned lookups and 100 indexed replacements. It
checked the final value after reopen. The byte counts are cumulative
allocator requests. Peak process RSS is reported separately.

| Platform and workload | Allocation requests | Requested bytes |
| --- | ---: | ---: |
| macOS, 1,000 planned lookups | 24,000 → 23,000 | 1,794,000 → 1,771,000 |
| macOS, 100 indexed replacements | 6,300 → 4,500 | 499,280 → 441,580 |
| Pi, 1,000 planned lookups | 24,000 → 23,000 | 1,794,000 → 1,771,000 |
| Pi, 100 indexed replacements | 6,300 → 4,500 | 497,680 → 439,980 |

## Paired document workloads

Each release run preloaded 500 documents. One or three clients performed
300 durable replacements and matching unique indexed lookups each.
Three rounds rotated the EMDA `83d710f6` baseline, the candidate and,
for the ordinary-store case, bundled SQLite 3.49.1 using WAL with
`synchronous=FULL`. Each run verified its primary rows and indexes
after reopening. Two platforms ran the same fixture. CPU and peak RSS
cover the embedded benchmark process including setup and reopening.
Query and replacement latency pools timed samples across rounds. CPU,
peak RSS and throughput are medians of the per-run values.

### macOS 27.0 on Apple M6

EMDA used the V2 witness. The macOS SQLite fixture leaves SQLite’s
`fullfsync` pragma off. Its samples are in the archive with the complete
configuration. The direct engine comparison below uses the Pi fixture.

| Store | Clients | Lookup p50 / p95 (µs) | Replace p50 / p95 (µs) | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary | 1 | 31.48/49.75 → 32.25/51.71 | 3929.31/4018.83 → 3932.33/4009.33 | 81.30 → 88.70 | 4.44 → 4.39 |
| Ordinary | 3 | 74.19/179.04 → 59.67/168.50 | 6953.60/7983.38 → 6954.58/7995.54 | 213.70 → 201.76 | 4.50 → 4.52 |
| Checkpoint | 1 | 35.62/61.71 → 37.75/61.54 | 3922.69/4036.88 → 3924.69/4022.25 | 85.98 → 90.52 | 5.16 → 4.88 |
| Checkpoint | 3 | 40.17/112.21 → 42.40/137.92 | 9928.90/15968.58 → 9950.06/15949.54 | 279.96 → 285.41 | 5.56 → 5.44 |

The ordinary store used less CPU at three clients. One-client
ordinary CPU and three-client checkpoint lookup p95 increased.
Durable replacement medians were within 0.3% of the baseline.

### Raspberry Pi 5, NVMe and ext4

EMDA used the V3 witness. These six rounds pinned all processes in
the comparison to CPUs 0–1. An earlier three-round series without
affinity observed an 83% CPU increase at three ordinary-store
clients. With affinity set, three of six pairs still used more CPU
and median throughput fell 5.9%. The candidate also increased
one-client checkpoint lookup p95.

| Engine | Clients | Lookup p50 / p95 (µs) | Replace p50 / p95 (µs) | CPU (ms) | Peak RSS (MiB) | Operations/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| EMDA ordinary | 1 | 14.26/47.22 → 14.08/36.35 | 1084.60/1241.83 → 1087.25/1213.16 | 31.18 → 31.86 | 4.31 → 4.19 | 1782 → 1760 |
| SQLite WAL/FULL | 1 | 7.89/19.41 | 1120.64/1219.40 | 27.11 | 4.30 | 1729 |
| EMDA ordinary | 3 | 15.47/33.93 → 15.54/33.50 | 2163.13/2398.40 → 2155.68/2413.18 | 73.40 → 81.77 | 4.39 → 4.34 | 3166 → 2980 |
| SQLite WAL/FULL | 3 | 8.35/19.96 | 1080.72/1241.68 | 66.20 | 4.59 | 2160 |
| EMDA checkpoint | 1 | 15.63/26.24 → 18.04/50.76 | 1079.76/1181.83 → 1085.01/1219.90 | 35.03 → 37.06 | 4.50 → 4.48 | 1809 → 1766 |
| EMDA checkpoint | 3 | 20.30/50.67 → 19.63/30.43 | 3301.86/3917.69 → 3278.68/3482.57 | 104.51 → 93.16 | 5.02 → 4.97 | 1743 → 1780 |

SQLite led indexed lookup latency and three-client replacement
p50. The EMDA ordinary fixture completed more lookup-and-replacement
cycles per second at three clients. Each engine has its own
write-coordination strategy, so request latency and aggregate
throughput can rank the engines differently.

The measured matrices verified 72,000 indexed lookups, 72,000
replacements and 60,000 primary and index mappings after reopening.
The candidate passed 55 document unit tests and five integration suites
on macOS, plus 70 document unit tests on Linux.

The existing encoder stays on `main`. The isolated reduction in
allocator requests came with mixed CPU and latency, including a
three-client ordinary throughput loss on the Pi.

The [raw archive](raw-results.tar.gz) includes the candidate patch,
probe, binary hashes, platform records and the three measured matrices.
The Pi affinity run used `taskset -c 0-1 python3 measure.py 300 6`.

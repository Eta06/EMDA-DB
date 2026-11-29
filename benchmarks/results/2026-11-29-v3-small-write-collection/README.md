# Small-write collection on the Linux V3 Store

This optimization reduces the number of synchronization rounds small
concurrent writes wait through. On Raspberry Pi 5 NVMe ext4, the
16-client mixed window dropped from 2.259 to 1.230 seconds. Write p50
dropped from 2.199 to 1.188 ms and process CPU from 314 to 202 ms.
SQLite retained the fastest individual write p50 at that client count.

The [fixed-capacity experiment](../2026-11-29-preallocated-kv-store/README.md)
identified queue wait as a major latency cost alongside disk sync.
The [phase measurements](../2026-11-29-kv-commit-phases/README.md)
tested a short window in that experiment. Here both EMDA builds use
the normal V3 layout, witness, log synchronization and index
publication. The window requests 5 µs after a group of multiple small
single-key writes. It applies when the pending group contains only
small single-key records and is below the ordinary group limit.
Actual wait time depends on the scheduler.

The first V3 trial allowed the same window after any multi-record
group. It improved the 16-client mixed window from 2.306 to 1.206
seconds, but the three-client 1,000-key batch window increased from
5.23 to 6.96 ms. The production candidate excludes atomic batch
records and single-key records over 4 KiB from the collection
criterion.

Both V3 trials evaluated 180 cases, verifying 900,300 exact keys and
values through reopen or Redis restart in each trial. Each used the
[version-pinned setup](../2026-11-29-current-durable-kv/README.md)
with 8-byte keys and 64-byte values, Redis AOF with sync on every
write, SQLite WAL with FULL sync and LMDB data and metadata sync.
The mixed workload does 1,000 individual writes per client, with a
read after each acknowledgement. The single and batch workloads do
one request per client with one and 1,000 keys respectively.

## Matched measurements

Each cell pools the write latency samples from three rotated rounds.
Wall time, throughput, CPU and RSS are medians of the three runs.
The table compares the stock V3 Store with the narrowed candidate on
the same host.

| Workload | Clients | Baseline p50 / p95 / p99 (ms) | Candidate p50 / p95 / p99 (ms) | Window baseline → candidate (ms) | Keys/s baseline → candidate | CPU baseline → candidate (ms) | RSS baseline → candidate (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | 1.079 / 1.151 / 1.312 | 1.078 / 1.285 / 2.387 | 1,097.92 → 1,072.31 | 911 → 933 | 43.3 → 33.5 | 2.91 → 2.91 |
| mixed | 3 | 1.990 / 2.569 / 4.552 | 1.107 / 1.203 / 1.271 | 1,925.83 → 1,122.52 | 1,558 → 2,673 | 122.2 → 52.2 | 3.70 → 3.70 |
| mixed | 16 | 2.199 / 2.808 / 5.279 | 1.188 / 2.179 / 3.738 | 2,259.06 → 1,229.72 | 7,083 → 13,011 | 314.0 → 202.1 | 8.78 → 8.77 |
| writes | 1 | 1.074 / 1.290 / 2.195 | 1.079 / 1.291 / 1.525 | 1,064.83 → 1,064.26 | 939 → 940 | 25.6 → 26.0 | 2.91 → 2.89 |
| writes | 3 | 1.998 / 2.482 / 4.437 | 1.108 / 1.206 / 1.321 | 1,922.20 → 1,121.20 | 1,561 → 2,676 | 105.1 → 44.5 | 3.66 → 3.59 |
| writes | 16 | 2.200 / 2.801 / 5.374 | 1.221 / 2.877 / 5.184 | 2,271.46 → 1,430.84 | 7,044 → 11,182 | 276.8 → 243.5 | 8.55 → 8.48 |
| batch | 1 | 5.107 / 6.930 / 6.930 | 5.226 / 8.226 / 8.226 | 5.21 → 5.33 | 191,986 → 187,760 | 6.0 → 6.0 | 3.22 → 3.20 |
| batch | 3 | 9.142 / 9.391 / 9.391 | 9.222 / 12.347 / 12.347 | 9.26 → 9.60 | 323,895 → 312,559 | 8.4 → 8.4 | 4.33 → 4.00 |
| batch | 16 | 21.108 / 25.041 / 25.391 | 22.328 / 24.215 / 26.689 | 23.93 → 24.43 | 668,728 → 655,052 | 38.4 → 37.8 | 10.08 → 10.06 |
| single | 1 | 2.258 / 2.474 / 2.474 | 2.276 / 3.519 / 3.519 | 2.29 → 2.31 | 437 → 433 | 2.3 → 2.6 | 2.50 → 2.50 |
| single | 3 | 2.475 / 4.882 / 4.882 | 2.209 / 4.500 / 4.500 | 4.85 → 3.69 | 619 → 813 | 2.2 → 2.5 | 2.55 → 2.55 |
| single | 16 | 2.258 / 2.395 / 2.434 | 2.189 / 2.319 / 2.369 | 2.49 → 2.43 | 6,425 → 6,591 | 3.6 → 3.8 | 2.97 → 2.98 |

## Mixed workload against stable competitors

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | Client CPU (s) | Peak client RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA V3 candidate | 1.078 / 1.285 / 2.387 | 1.072 | 933 | 0.033 | 2.91 |
| 1 | SQLite 3.54.1 | 1.104 / 1.370 / 2.726 | 1.063 | 940 | 0.058 | 4.27 |
| 1 | LMDB 1.0.2 | 0.989 / 1.152 / 1.749 | 1.015 | 985 | 0.133 | 18.09 |
| 1 | Redis 8.12.0 | 1.185 / 1.605 / 2.720 | 1.323 | 756 | 0.588 | 31.62 |
| 3 | EMDA V3 candidate | 1.107 / 1.203 / 1.271 | 1.123 | 2,673 | 0.052 | 3.70 |
| 3 | SQLite 3.54.1 | 0.464 / 1.162 / 1.224 | 2.205 | 1,361 | 0.104 | 4.95 |
| 3 | LMDB 1.0.2 | 3.046 / 5.944 / 8.661 | 3.222 | 931 | 0.351 | 18.77 |
| 3 | Redis 8.12.0 | 2.083 / 2.925 / 7.169 | 3.380 | 888 | 1.089 | 32.98 |
| 16 | EMDA V3 candidate | 1.188 / 2.179 / 3.738 | 1.230 | 13,011 | 0.202 | 8.77 |
| 16 | SQLite 3.54.1 | 0.463 / 1.137 / 1.410 | 10.354 | 1,545 | 0.655 | 9.62 |
| 16 | LMDB 1.0.2 | 16.364 / 34.996 / 46.543 | 16.993 | 942 | 1.464 | 25.59 |
| 16 | Redis 8.12.0 | 2.574 / 4.927 / 11.559 | 5.672 | 2,821 | 5.125 | 41.75 |

CPU and RSS in these tables refer to the benchmark process, including
setup and reopen. Redis ran over loopback TCP on separate cores and its
server used 0.720 CPU seconds in the
16-client window, with 26.80
MiB peak RSS. The closed-loop embedded and service paths include
different client overheads.

The candidate had the fastest completion time in nine of 12 workload
and client-count cells against the three stable rivals. It had the
lowest write p50 in four of 12. In the mixed workload it finished 4.61×
as many keys per second as loopback Redis at 16 clients. The remaining
four original mixed gaps are the one-client completion time and
individual write p50 at one, three and 16 clients.

## Validation

Warnings-denied all-target Clippy, 655 selected storage tests and
eight atomic batch integration tests passed on Linux. The storage
suite includes interruptions, failed synchronization, poisoning,
and publication ordering. The existing sync remains a prerequisite
for acknowledgement. This change does not perform a storage format
migration or qualify the separate fixed-capacity prototype.

A separate 24-round alternating batch control verified 960,000 exact
keys. The three-client median completion was 5.061 ms before and
5.061 ms after. One-client batch completion moved from 2.572 to 2.554
ms and 16-client completion from 21.836 to 21.520 ms. P99 batch
latency moved from 5.446 to 5.740 ms at three clients and from 24.566
to 25.462 ms at 16 clients.

The initial one-client mixed rotation showed a p99 increase from
1.312 to 2.387 ms, with effectively unchanged p50. A separate
eight-round alternating control verified 16,000 keys and measured
p50 / p95 / p99 of 1.071 / 1.269 / 2.203 ms before and
1.067 / 1.139 / 1.309 ms after. The initial p99 increase did not
repeat. The 16-client write-only cell in the full matrix did show
a p95 increase from 2.801 to 2.877 ms.

## Reproduction

Use the [version-pinned benchmark command](../../../docs/BENCHMARKS.md#durable-kv-against-version-pinned-competitors)
with both EMDA builds and workloads `mixed writes batch single`.
The isolated baseline revision is `686cf6be`. Apply the respective
archived patches to separate disposable copies for the original
trial and for the narrowed change. The original trial used
`EMDA_KV_PROBE_GRACE_US=5`. The narrowed change needs no environment
option. The [summary](summary.json) and [raw archive](raw-results.tar.gz)
include the original trials, batch and one-client controls,
test logs, source patches and the binary digests.

# Selective completion wakes in the Linux preallocated Store

This run compares the integrated candidate at `297307e6` with the
published preallocated Store. The candidate lets small writers in a
contended Linux group wait on a private signal and return after
successful publication without reacquiring the shared queue mutex.
Both file data syncs still precede success. Low-contention and atomic
batch requests follow the shared condition-variable path.

The matched runs used a Pi 5 NVMe ext4 volume and CPUs 0–1.
The Rust API and SQLite 3.54.1 and LMDB 1.0.2 ran embedded.
Redis 8.12.0 ran over loopback TCP on CPUs 2–3 with AOF
`appendfsync=always`. SQLite used WAL/FULL. LMDB committed data and
metadata synchronously. Both EMDA variants opened with a 2 MiB reserve
and 8 MiB ceiling in this matrix. Process CPU and peak RSS include
setup and verification. Redis client and server resources are
recorded separately.

## Regular matrix

The 240 runs across 1, 3, 8 and 16 clients verified exactly
1,260,420 reopened key/value pairs. Across four workloads and
four client counts, the candidate had the lowest completion
time versus the three competitors in 16 of 16 cells and the
lowest pooled write median in 11 of 16 cells.

| Original target | Candidate | Fastest competitor | Paired wins |
| --- | ---: | ---: | ---: |
| One-client mixed write p50 | 0.482 ms | LMDB 1.007 ms | 3/3 |
| One-client mixed window | 481.643 ms | SQLite 1,019.012 ms | 3/3 |
| Three-client mixed write p50 | 0.498 ms | SQLite 0.469 ms | 1/3 |
| Sixteen-client mixed write p50 | 0.559 ms | SQLite 0.463 ms | 0/3 |

| Clients | Engine | Mixed write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | Process CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.478 / 0.593 / 0.617 | 492.470 | 2,031 | 46.5 | 3.08 |
| 1 | EMDA candidate | 0.482 / 0.502 / 0.515 | 481.643 | 2,076 | 38.7 | 3.08 |
| 1 | SQLite | 1.106 / 1.225 / 1.557 | 1019.012 | 981 | 51.3 | 4.33 |
| 1 | LMDB | 1.007 / 1.027 / 1.706 | 1028.931 | 972 | 136.9 | 18.14 |
| 1 | Redis TCP client | 1.196 / 1.807 / 5.210 | 1579.777 | 633 | 644.9 | 31.62 |
| 3 | EMDA control | 0.487 / 0.636 / 0.678 | 493.431 | 6,080 | 66.8 | 3.89 |
| 3 | EMDA candidate | 0.498 / 0.642 / 1.117 | 580.486 | 5,168 | 115.0 | 3.89 |
| 3 | SQLite | 0.469 / 1.224 / 1.550 | 2216.505 | 1,353 | 137.5 | 5.02 |
| 3 | LMDB | 3.028 / 5.215 / 8.108 | 3092.061 | 970 | 272.6 | 18.80 |
| 3 | Redis TCP client | 2.094 / 2.677 / 5.942 | 3255.028 | 922 | 1095.8 | 32.97 |
| 8 | EMDA control | 0.522 / 0.562 / 0.614 | 529.938 | 15,096 | 118.3 | 5.88 |
| 8 | EMDA candidate | 0.542 / 0.688 / 2.302 | 554.223 | 14,435 | 161.7 | 5.22 |
| 8 | SQLite | 0.461 / 1.179 / 1.455 | 5446.947 | 1,469 | 301.3 | 6.64 |
| 8 | LMDB | 8.188 / 16.733 / 22.457 | 8599.304 | 930 | 853.3 | 20.92 |
| 8 | Redis TCP client | 2.355 / 3.618 / 9.289 | 5016.951 | 1,595 | 2402.2 | 36.25 |
| 16 | EMDA control | 0.572 / 0.617 / 0.664 | 580.011 | 27,586 | 206.0 | 9.09 |
| 16 | EMDA candidate | 0.559 / 0.659 / 1.171 | 575.180 | 27,817 | 200.9 | 9.14 |
| 16 | SQLite | 0.463 / 1.158 / 1.495 | 10336.732 | 1,548 | 601.2 | 10.12 |
| 16 | LMDB | 16.429 / 35.107 / 46.981 | 17127.278 | 934 | 1511.5 | 25.28 |
| 16 | Redis TCP client | 2.566 / 4.971 / 10.806 | 5703.157 | 2,805 | 4907.8 | 41.33 |

The 16-client candidate reduced the pooled write median by
2.3% compared with the EMDA control. Its p99 rose from 0.664 to
1.171 ms. In that cell it beat SQLite's p99 of 1.495 ms and
finished about 18 times sooner. Redis used a separate TCP client
and server. The engine's server readings are in the summary.

The candidate also increased mixed p99 at 3 and 8 clients. At 8
clients the largest paired difference was in round 1, where
candidate p99 was 4.463 ms and the control was 0.555 ms. Rounds
2 and 3 had candidate p99 of 0.737 and 0.615 ms versus
0.869 and 0.637 ms for the control. The 3-client fixture stays
below the private-wait threshold, and the source does not establish
the cause of its timing difference. The candidate is held for a
paired repeat of the tail behavior and a comparison with a higher
enablement threshold.

## First scale tier

The 20 batch runs issued 64 atomic thousand-key operations per
client, or 192,000 keys with 3 clients and 1,024,000 with 16.
They verified 12,160,000 exact pairs after reopening.

| Clients | Engine | Batch p50 / p95 / p99 (ms) | Window (ms) | Keys/s | Process CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA control | 5.396 / 6.940 / 8.649 | 347.791 | 552,056 | 455.3 | 30.63 |
| 3 | EMDA candidate | 6.387 / 12.645 / 14.465 | 452.722 | 424,102 | 507.4 | 31.30 |
| 3 | SQLite | 2.685 / 7.643 / 233.422 | 672.532 | 285,488 | 332.0 | 6.05 |
| 3 | LMDB | 8.343 / 15.283 / 21.121 | 568.511 | 337,725 | 421.3 | 43.21 |
| 3 | Redis TCP client | 8.925 / 14.347 / 16.108 | 637.533 | 301,161 | 1567.8 | 36.69 |
| 16 | EMDA control | 23.416 / 26.801 / 28.362 | 1473.300 | 695,038 | 2666.2 | 167.55 |
| 16 | EMDA candidate | 24.451 / 35.940 / 41.929 | 1649.162 | 620,921 | 2715.3 | 157.16 |
| 16 | SQLite | 2.762 / 5.678 / 1133.702 | 3308.403 | 309,515 | 1843.9 | 9.18 |
| 16 | LMDB | 49.954 / 103.319 / 145.034 | 3319.764 | 308,456 | 2148.3 | 162.74 |
| 16 | Redis TCP client | 51.631 / 104.408 / 130.408 | 3702.770 | 276,550 | 7185.5 | 51.73 |

At 1,024,000 keys the published EMDA control finished in
1.473 s and the candidate in 1.649 s. Both led the overall
window among the three competitors. SQLite led the write median
and had p99 above one second. These early scale results establish
throughput and tail behavior at this tier. Higher-volume batch
and mixed tiers are separate pending runs.

## Verification

Linux warnings-denied all-target Clippy and 668 tests passed,
including the explicit private-wait success and injected
sync-failure cases. macOS library checks passed on stable and
Rust 1.85.0. The first Linux lint launch lacked the repository's
fuzz fixtures. The rerun included them.

The exact candidate also survived six ext4 block replays in
a disposable VM. Three 16-writer fixtures were replayed at
1,024 and 8,192 acknowledged keys. All 27,648 reopened pairs
matched, including after growth from 256 to 768 KiB. A
process-local Linux filter separately returned EOPNOTSUPP for
93 relative private waits. The condition-variable fallback
completed and exactly reopened 1,024 pairs. Block replay is
[limited to the software flush model](../2026-11-29-kv-preallocated-block-replay/README.md).
Physical Pi power-cut qualification remains open.

[All workload cells and paired targets](summary.json) include
p50, p95, p99, throughput, CPU and memory. Reproduce the
candidate by applying the archived source diff at `9de96094`.
The [raw archive](raw-results.tar.gz) includes the raw
measurements, driver commands, source/binary digests and test
evidence. The regular baseline used the release binary from
`9e9ee0c5`, which has the same engine source as `9de96094`.

# Streamline durable KV index publication

The candidate allocates a vector for prepared index updates
only when a group contains atomic batch entries. After the
durability barrier it takes the index write lock directly
when the root is unshared. For a shared snapshot it releases
the lock while cloning and rechecks the root before publishing.
The two independent syncs, acknowledgment order, read-set
validation, and encoded records stay the same.

On RyzenServer x86-64 ext4, both embedded builds used
preallocated Store on CPUs 0–1. SQLite 3.54.1 used WAL/FULL
and a 15-second busy timeout for the mixed tests. Seven
rounds at each client count used 1,000 single-key writes
and immediate reads per client. Three rotations ran 4,096,000
atomic batch keys per Store. **All 48 cases verified 24,975,000
exact pairs**. The candidate binary passed all-target
warnings-denied Clippy and 66 tests on AydinServer. These
include shared snapshot races and pipelined publication. The
pinned Aydin timings stopped at 23 cases after SQLite's
sixteen-client lock timeout reached the same position on
retry. Ryzen results use a complete separate rotation.

The candidate improved the sixteen-client paired write
median by 13.50 µs and p99 by 186.30 µs versus current EMDA.
At three clients it increased the paired median by 13.72 µs.
It led all paired p99 and completion results versus SQLite
at both client counts. SQLite led six of seven candidate
medians at three clients and all seven at sixteen. The
candidate remains experimental.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Write window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | control | 268.84 / 461.82 / 642.83 | 288.51 | 10,398 | 0.079 | 4.57 |
| mixed | 3 | candidate | 275.32 / 468.22 / 718.88 | 304.87 | 9,840 | 0.084 | 4.58 |
| mixed | 3 | sqlite | 250.34 / 1,147.59 / 1,540.26 | 1,425.73 | 2,104 | 0.154 | 5.73 |
| mixed | 16 | control | 381.07 / 626.81 / 969.04 | 411.85 | 38,849 | 0.213 | 9.54 |
| mixed | 16 | candidate | 372.37 / 594.45 / 862.62 | 398.36 | 40,164 | 0.202 | 9.50 |
| mixed | 16 | sqlite | 210.55 / 831.42 / 1,218.83 | 5,231.69 | 3,058 | 0.625 | 10.90 |
| batch-4m | 16 | control | 15,043.43 / 20,865.00 / 28,516.74 | 3,895.44 | 1,051,486 | 6.924 | 650.82 |
| batch-4m | 16 | candidate | 14,496.11 / 19,886.92 / 27,338.05 | 3,834.54 | 1,068,185 | 6.717 | 630.24 |

| Workload | Clients | Build | Reference | p50 wins | p99 wins | Completion wins | Median paired p50 difference (µs) |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| mixed | 3 | candidate | control | 2/7 | 3/7 | 2/7 | +13.72 |
| mixed | 3 | candidate | sqlite | 1/7 | 7/7 | 7/7 | +26.74 |
| mixed | 3 | control | sqlite | 4/7 | 7/7 | 7/7 | -3.62 |
| mixed | 16 | candidate | control | 4/7 | 6/7 | 5/7 | -13.50 |
| mixed | 16 | candidate | sqlite | 0/7 | 7/7 | 7/7 | +158.79 |
| mixed | 16 | control | sqlite | 0/7 | 7/7 | 7/7 | +166.50 |
| batch-4m | 16 | candidate | control | 2/3 | 2/3 | 2/3 | -416.23 |

CPU and RSS include setup through exact reopen.
[Verified Ryzen results](ryzen-summary.json) ·
[Raw results, source patch, test logs and preserved Aydin prefixes](raw-results.tar.gz).

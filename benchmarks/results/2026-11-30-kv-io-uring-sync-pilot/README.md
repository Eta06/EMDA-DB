# Linux x86 durable KV file synchronization pilot

EMDA's preallocated store synchronizes its data file and commit boundary
before acknowledging a write. The control overlaps these operations using
a dedicated data-sync thread. The prototype submits both data-only syncs
with registered file descriptors and waits for two successful completions.
The writes finish before submission. Recovery and the on-disk format
are shared with the control.

The embedded Rust fixture ran on two vCPUs under Linux 6.1.0-56 with
ext4 on a virtual disk. In six pairwise rotated rounds per client count,
each client wrote 1,000 keys and verified the result immediately after
each commit. All 36 cases verified 240,000 exact key/value pairs after
reopening. Each configuration passed the four preallocated-log and
eight atomic-batch tests. CPU and peak RSS cover each entire process.

| Clients | Sync | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Completion (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | current | 491.6 / 614.7 / 1039.0 | 2.9 / 6.6 / 12.5 | 569.29 | 1,757 | 0.100 | 3.42 |
| 1 | ring | 497.8 / 605.7 / 1217.6 | 3.0 / 6.6 / 13.7 | 585.58 | 1,708 | 0.109 | 3.53 |
| 3 | current | 532.8 / 3239.0 / 9787.4 | 2.7 / 6.2 / 16.1 | 626.67 | 4,787 | 0.141 | 4.17 |
| 3 | ring | 535.8 / 685.9 / 1376.7 | 2.7 / 5.1 / 7.7 | 628.07 | 4,777 | 0.152 | 4.33 |
| 16 | current | 703.2 / 2843.4 / 5792.4 | 1.6 / 4.2 / 8.5 | 1290.55 | 12,398 | 0.332 | 9.19 |
| 16 | ring | 671.0 / 2998.6 / 9759.3 | 1.5 / 4.4 / 8.8 | 759.03 | 21,079 | 0.300 | 9.20 |


The ring had zero of six completion wins at one client and two of six
at sixteen clients. Its sixteen-client median completion across rounds
was lower. The fourth control round took 1.801 s, and the two values
used for the control median were 0.780 s and 1.801 s.
The ring's pooled sixteen-client p99 rose from 5.792 to 9.759 ms.
At three clients, two slow control rounds account for most of the
pooled tail advantage. The paired results and the one-client slowdown
do not support adopting this change.

[Summary](summary.json) records paired wins, aggregate metrics, and
the binary fingerprint. The [raw archive](raw-results.tar.gz) includes
all samples, the prototype generator, pinned lockfile, commands, and
test output.

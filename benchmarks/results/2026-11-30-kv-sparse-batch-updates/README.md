# Sparse preparation for mixed commit groups on Pi 5

This benchmark isolates the batch-update allocation from the
earlier [group-buffer reuse experiment](../2026-11-30-kv-protected-group-reuse/README.md).
The control allocates one optional temporary update slot per
entry in a commit group. The candidate uses an initially empty
vector and adds an element only for an actual atomic batch.
Both prepare batch updates before sync and apply them in log
order after the independent log and boundary syncs.

Both EMDA binaries were built from the recorded source revision.
The candidate patch changes only this preparation and consumption
of temporary updates. The same preallocated Store and workload run
in both binaries. SQLite 3.54.1 uses WAL/FULL and a 15-second busy
timeout. Seven rotated rounds at one, three, and sixteen clients
run on CPUs 0–1 on native Pi 5 NVMe ext4. Each client writes 1,000
distinct values and reads each one back immediately.

All 63 successful cases verified 420,000 exact pairs on reopen.
CPU and peak RSS cover setup through verification. Pooled request
percentiles and paired round differences use the raw request
samples. The verifier also checks test results, run order and
binary digests.

No SQLite attempts hit their lock timeout in this matrix.
Warnings-denied Clippy and 26 Rust tests passed, covering atomic
batches, preallocated recovery, group commit limits, and read-set
validation.

| Clients | Engine | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 475.11 / 491.78 / 509.05 | 1.35 / 1.70 / 2.44 | 482.28 | 2,073 | 0.038 | 3.02 |
| 1 | EMDA sparse | 472.96 / 494.07 / 541.76 | 1.37 / 2.33 / 4.02 | 478.43 | 2,090 | 0.038 | 3.00 |
| 1 | SQLite | 1097.57 / 1211.50 / 1547.33 | 4.59 / 7.00 / 12.61 | 996.11 | 1,004 | 0.039 | 4.41 |
| 3 | EMDA sparse | 485.68 / 521.74 / 590.59 | 1.48 / 2.39 / 3.74 | 498.56 | 6,017 | 0.069 | 3.53 |
| 3 | SQLite | 473.24 / 1176.16 / 1285.53 | 4.35 / 7.67 / 15.91 | 2,228.01 | 1,346 | 0.113 | 5.09 |
| 3 | EMDA control | 488.61 / 518.31 / 628.79 | 1.52 / 2.41 / 3.63 | 502.18 | 5,974 | 0.066 | 3.53 |
| 16 | SQLite | 460.37 / 1115.74 / 1205.27 | 4.35 / 7.11 / 10.22 | 10,024.42 | 1,596 | 0.508 | 10.11 |
| 16 | EMDA control | 558.18 / 637.18 / 883.33 | 1.39 / 16.00 / 36.33 | 573.05 | 27,921 | 0.191 | 7.59 |
| 16 | EMDA sparse | 555.70 / 619.65 / 884.00 | 1.31 / 11.80 / 33.20 | 569.02 | 28,118 | 0.190 | 7.62 |

| Clients | Opponent | p50 wins | p99 wins | Completion wins | Paired p50 delta (µs) | Paired p99 delta (µs) | Paired completion delta (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 4/7 | 2/7 | 4/7 | -0.42 | +3.04 | -6.76 |
| 1 | SQLite | 7/7 | 7/7 | 7/7 | -625.71 | -774.85 | -522.87 |
| 3 | EMDA control | 5/7 | 4/7 | 5/7 | -1.94 | -14.54 | -6.25 |
| 3 | SQLite | 3/7 | 7/7 | 7/7 | +3.63 | -710.87 | -1,724.65 |
| 16 | EMDA control | 3/7 | 3/7 | 3/7 | +2.78 | +8.85 | +6.51 |
| 16 | SQLite | 0/7 | 6/7 | 7/7 | +92.76 | -540.98 | -9,436.08 |

Against the EMDA control the candidate lowered the three-client
paired write median by 1.94 µs and the completion window by 6.25 ms.
Its three-client test led SQLite on all paired completions and
write p99s, with a 3.63 µs higher paired write median. At sixteen
clients the paired median was 2.78 µs higher than the EMDA control
and 92.76 µs higher than SQLite. The pooled EMDA p50 at sixteen
clients moved in the other direction. The paired comparisons
show the round-to-round variation.

The allocation adjustment did not produce a consistent improvement
across client counts. The production coordinator keeps the existing
preparation. The [full durable KV matrix](../2026-11-30-kv-current-refresh-mixed/README.md)
contains the separate results against LMDB and Redis TCP.

[Verified results](summary.json) · [Raw samples, patch, and replay](raw-results.tar.gz)

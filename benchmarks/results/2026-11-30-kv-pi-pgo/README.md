# Profile-guided optimization for durable KV on Pi 5

The baseline and candidate use the same engine and benchmark source.
The candidate uses Rust 1.100.0 with profile-guided optimization.
The instrumented build trained on four separate cases, including
one- and eight-client preallocated writes, eight-client ordinary
writes, and a 512,000-key batch case. Training verified 529,000
exact pairs after reopening. LLVM 23.1.5 merged the profiles before
building the candidate for the same AArch64 target.
[The rustc guide to instrumentation PGO](https://doc.rust-lang.org/rustc/profile-guided-optimization.html)

The measured cases ran embedded on Pi 5 NVMe ext4 pinned to CPUs
0–1. Both EMDA builds independently synchronized log and boundary.
SQLite 3.54.1 used WAL/FULL with a 15-second busy timeout. Four
rotated one-client rounds and eight rounds each at three and
sixteen clients wrote 1,000 keys per client with immediate reads.
Three alternating sixteen-client batch rounds at 4,096,000 keys
per build used 1,000-key atomic requests. All **66 measured cases
verified 25,044,000 exact pairs** on reopen, with zero retries.
The candidate passed 45 durability, quota, and isolation tests.

At sixteen clients PGO reduced paired write p50 by **7.04 µs**
against standard EMDA, winning seven of eight rounds. Its pooled
p99 fell from 1,793.59 to 645.67 µs. It completed every SQLite
match sooner and won all eight paired p99 comparisons. SQLite
led all eight write medians, by **79.23 µs** at the paired median.
At three clients PGO raised the paired p50 by **6.09 µs** against
standard EMDA and trailed SQLite by **23.25 µs**.

At 4,096,000 keys PGO reached 798,979 keys/s against 782,053 for
standard EMDA. Process CPU fell from 7.627 to 7.346 s and peak RSS
fell from 379.94 to 374.03 MiB. It led two of three paired batch
medians and all three p99 comparisons. The default build profile
stays in place.

## Latency and resources

Percentiles pool request samples. Completion, throughput, CPU and
RSS use per-run medians. CPU and peak RSS cover setup through
exact reopen verification.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 474.20 / 503.00 / 663.37 | 1.43 / 2.94 / 4.30 | 481.20 | 2,078 | 0.038 | 2.98 |
| mixed | 1 | candidate | 471.80 / 488.48 / 509.72 | 1.22 / 1.59 / 2.50 | 479.06 | 2,087 | 0.036 | 2.97 |
| mixed | 1 | sqlite | 1,094.48 / 1,350.29 / 1,512.81 | 4.52 / 20.69 / 25.96 | 984.55 | 1,016 | 0.038 | 4.37 |
| mixed | 3 | baseline | 488.67 / 522.17 / 628.09 | 1.50 / 2.69 / 3.69 | 499.16 | 6,010 | 0.065 | 3.50 |
| mixed | 3 | candidate | 494.89 / 623.68 / 1,255.31 | 1.43 / 5.56 / 8.02 | 507.95 | 5,906 | 0.073 | 3.52 |
| mixed | 3 | sqlite | 482.48 / 1,196.46 / 1,465.42 | 4.50 / 11.80 / 21.76 | 2,201.33 | 1,363 | 0.118 | 5.06 |
| mixed | 16 | baseline | 556.04 / 793.61 / 1,793.59 | 1.37 / 10.78 / 34.05 | 559.95 | 28,574 | 0.186 | 6.74 |
| mixed | 16 | candidate | 542.09 / 593.15 / 645.67 | 1.30 / 16.91 / 32.46 | 556.95 | 28,728 | 0.178 | 6.93 |
| mixed | 16 | sqlite | 461.69 / 1,141.74 / 1,484.72 | 4.37 / 14.72 / 21.87 | 10,229.81 | 1,564 | 0.620 | 9.88 |
| batch | 16 | baseline | 20,085.65 / 26,612.86 / 34,554.57 | — | 5,237.50 | 782,053 | 7.627 | 379.94 |
| batch | 16 | candidate | 19,812.82 / 25,946.83 / 31,510.61 | — | 5,126.54 | 798,979 | 7.346 | 374.03 |

| Workload | Clients | Opponent | Paired p50 delta (µs) | p50 wins | p99 wins | Completion wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | -5.17 | 3/4 | 1/4 | 3/4 |
| mixed | 1 | sqlite | -622.31 | 4/4 | 4/4 | 4/4 |
| mixed | 3 | baseline | +6.09 | 2/8 | 3/8 | 3/8 |
| mixed | 3 | sqlite | +23.25 | 3/8 | 5/8 | 8/8 |
| mixed | 16 | baseline | -7.04 | 7/8 | 5/8 | 7/8 |
| mixed | 16 | sqlite | +79.23 | 0/8 | 8/8 | 8/8 |
| batch | 16 | baseline | -445.86 | 2/3 | 3/3 | 2/3 |

[Verified summary](summary.json) ·
[Raw samples, training runs, exact profile and scripts](raw-results.tar.gz)

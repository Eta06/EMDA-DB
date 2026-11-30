# Admit tiny durable KV records under one queue lock

The probe keeps the queue guard between capacity reservation and
submission for single mutations with encoded size up to 256 bytes.
The guard covers preparation of only those small records. Atomic
batches and larger records keep preparation outside the guard.
Deadlines are checked during reservation and before enqueue. The
preallocated Store still waits for independent log and boundary
syncs before publishing the index and acknowledging a write.

Pi 5 NVMe ext4 ran embedded EMDA and SQLite on CPUs 0–1. Baseline
uses the current engine. Control and candidate share a binary.
SQLite 3.54.1 uses WAL/FULL and a 15-second busy timeout. Four
rotated rounds at one client and eight rounds each at three and
sixteen clients wrote 1,000 keys per client with immediate reads.
Three alternating batch rounds per probe setting wrote 4,096,000
keys per case in 1,000-key atomic requests. The 86 cases verified
**25,200,000 exact pairs** on reopen with zero retries. The
candidate passed 67 storage, deadline, quota and waiter tests.

At three clients the candidate led the same-binary control's
paired write median by **9.22 µs** in six of eight rounds and led
the production baseline by **1.87 µs** in five of eight. Against
SQLite it split the rounds four to four and trailed by **4.41 µs**
at the paired median. Candidate p99 pooled to 805.07 µs, versus
776.05 µs for the production baseline and 901.83 µs for the
same-binary control.

At sixteen clients the candidate trailed the production baseline
paired median by **3.12 µs** and SQLite by **90.01 µs**. It beat
SQLite in all eight paired completion and p99 comparisons.
Batch groups fall outside the changed branch. Their throughput,
CPU and memory observations describe variation in the controls.
The engine keeps the existing admission path.

## Latency and resources

Latency percentiles pool request samples. Window, throughput,
CPU and RSS use per-run medians. Process CPU and RSS cover setup
through exact reopen verification.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 477.94 / 505.00 / 610.37 | 1.43 / 2.72 / 4.95 | 485.99 | 2,058 | 0.042 | 2.98 |
| mixed | 1 | control | 476.91 / 601.02 / 751.03 | 1.37 / 8.00 / 9.26 | 474.85 | 2,106 | 0.041 | 2.98 |
| mixed | 1 | candidate | 474.04 / 490.35 / 506.39 | 1.31 / 1.59 / 2.43 | 479.98 | 2,083 | 0.037 | 2.98 |
| mixed | 1 | sqlite | 1,089.81 / 1,258.46 / 1,720.61 | 4.45 / 18.98 / 23.05 | 982.98 | 1,017 | 0.036 | 4.38 |
| mixed | 3 | baseline | 490.48 / 551.41 / 776.05 | 1.46 / 2.85 / 4.65 | 496.34 | 6,044 | 0.063 | 3.52 |
| mixed | 3 | control | 494.54 / 604.85 / 901.83 | 1.44 / 2.69 / 7.54 | 501.78 | 5,979 | 0.064 | 3.51 |
| mixed | 3 | candidate | 486.04 / 548.31 / 805.07 | 1.43 / 3.06 / 5.93 | 498.06 | 6,023 | 0.064 | 3.52 |
| mixed | 3 | sqlite | 484.76 / 1,198.57 / 2,109.46 | 4.41 / 13.43 / 23.70 | 2,285.27 | 1,313 | 0.125 | 5.06 |
| mixed | 16 | baseline | 552.70 / 767.35 / 1,408.55 | 1.35 / 12.72 / 34.13 | 564.12 | 28,363 | 0.185 | 7.17 |
| mixed | 16 | control | 553.91 / 694.42 / 1,304.13 | 1.35 / 8.02 / 34.44 | 565.27 | 28,305 | 0.187 | 7.17 |
| mixed | 16 | candidate | 553.44 / 634.85 / 1,090.31 | 1.33 / 14.61 / 34.67 | 570.28 | 28,057 | 0.185 | 6.73 |
| mixed | 16 | sqlite | 461.80 / 1,137.22 / 1,486.00 | 4.32 / 14.30 / 22.26 | 10,086.04 | 1,586 | 0.600 | 9.88 |
| batch | 16 | control | 20,122.67 / 28,356.16 / 36,853.29 | — | 5,347.10 | 766,023 | 7.715 | 371.80 |
| batch | 16 | candidate | 19,798.45 / 26,934.52 / 33,950.00 | — | 5,209.41 | 786,269 | 7.598 | 378.20 |

| Workload | Clients | Opponent | Paired p50 delta (µs) | p50 wins | p99 wins | Completion wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | -4.32 | 3/4 | 3/4 | 2/4 |
| mixed | 1 | control | +5.23 | 1/4 | 3/4 | 1/4 |
| mixed | 1 | sqlite | -616.89 | 4/4 | 4/4 | 4/4 |
| mixed | 3 | baseline | -1.87 | 5/8 | 4/8 | 4/8 |
| mixed | 3 | control | -9.22 | 6/8 | 4/8 | 4/8 |
| mixed | 3 | sqlite | +4.41 | 4/8 | 7/8 | 8/8 |
| mixed | 16 | baseline | +3.12 | 3/8 | 4/8 | 4/8 |
| mixed | 16 | control | -3.19 | 5/8 | 5/8 | 4/8 |
| mixed | 16 | sqlite | +90.01 | 0/8 | 8/8 | 8/8 |
| batch | 16 | control | -308.06 | 3/3 | 3/3 | 3/3 |

[Verified summary](summary.json) ·
[Raw results, probe patch, test log and benchmark scripts](raw-results.tar.gz)

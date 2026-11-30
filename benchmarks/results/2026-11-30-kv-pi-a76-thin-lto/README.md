# Cortex-A76 and ThinLTO for durable KV on Pi 5

Both EMDA binaries use the same engine and benchmark sources.
The candidate uses Rust 1.100.0, `-C target-cpu=cortex-a76`,
ThinLTO and eight release codegen units. These settings describe
a Pi-targeted experiment. Both EMDA builds independently synchronize
the log and commit boundary before acknowledging writes.

The native Pi 5 NVMe ext4 fixture pinned all processes to CPUs 0–1.
Embedded SQLite 3.54.1 used WAL/FULL and a 15-second busy timeout.
Four one-client rotations and eight three- and sixteen-client
rotations wrote and immediately read 1,000 keys per client. Three
alternating batch rounds wrote 4,096,000 keys per EMDA build per
round, using 1,000-key atomic requests. All 66 cases verified
**25,044,000 exact pairs** on reopen, with zero retries. The tuned
release build passed 45 storage, boundary and isolation tests.

At sixteen clients the tuned binary cut the paired write p50 by
**15.28 µs** against standard EMDA, winning seven of eight rounds.
It also led seven paired p99 and completion comparisons. SQLite
led all eight sixteen-client write medians by **77.16 µs** at the
paired median. The tuned build led all eight completions and paired
p99s against SQLite. At three clients the tuned binary's paired
write median rose by **18.98 µs** against standard EMDA and trailed
SQLite by **15.48 µs**. The default release profile stays in place.

At 4,096,000 keys the tuned build reached 776,962 keys/s, compared
with 772,550 for standard EMDA. Process CPU was 7.569 versus 7.639 s
and peak RSS 366.50 versus 373.69 MiB. It won one of three paired
batch medians and two of three completion comparisons.

## Latency and resources

Latency percentiles pool request samples. Completion, throughput,
CPU and RSS use per-run medians. Process CPU and peak RSS cover
setup through exact reopen verification.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 473.44 / 500.94 / 544.09 | 1.48 / 2.80 / 3.59 | 480.87 | 2,080 | 0.038 | 2.98 |
| mixed | 1 | candidate | 466.67 / 486.07 / 498.04 | 1.33 / 1.65 / 2.39 | 470.80 | 2,124 | 0.037 | 3.04 |
| mixed | 1 | sqlite | 1,099.57 / 1,362.38 / 1,829.98 | 4.57 / 19.50 / 23.61 | 1,002.09 | 998 | 0.038 | 4.38 |
| mixed | 3 | baseline | 488.63 / 529.20 / 623.48 | 1.46 / 2.30 / 3.69 | 498.93 | 6,013 | 0.065 | 3.50 |
| mixed | 3 | candidate | 499.72 / 642.48 / 1,076.55 | 1.43 / 5.41 / 8.31 | 512.70 | 5,851 | 0.074 | 3.58 |
| mixed | 3 | sqlite | 498.24 / 1,204.09 / 1,425.14 | 4.59 / 15.20 / 22.35 | 2,220.04 | 1,351 | 0.118 | 5.06 |
| mixed | 16 | baseline | 560.94 / 805.76 / 2,037.40 | 1.39 / 12.28 / 34.35 | 600.20 | 26,658 | 0.198 | 7.17 |
| mixed | 16 | candidate | 547.26 / 601.24 / 632.66 | 1.30 / 16.67 / 33.17 | 560.15 | 28,564 | 0.183 | 6.77 |
| mixed | 16 | sqlite | 464.81 / 1,152.94 / 1,494.38 | 4.43 / 14.33 / 22.22 | 10,312.00 | 1,552 | 0.607 | 10.14 |
| batch | 16 | baseline | 20,519.78 / 28,278.07 / 36,309.18 | — | 5,301.92 | 772,550 | 7.639 | 373.69 |
| batch | 16 | candidate | 20,248.91 / 26,562.30 / 34,417.79 | — | 5,271.82 | 776,962 | 7.569 | 366.50 |

| Workload | Clients | Opponent | Paired p50 delta (µs) | p50 wins | p99 wins | Completion wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | -7.06 | 3/4 | 4/4 | 3/4 |
| mixed | 1 | sqlite | -632.28 | 4/4 | 4/4 | 4/4 |
| mixed | 3 | baseline | +18.98 | 2/8 | 3/8 | 2/8 |
| mixed | 3 | sqlite | +15.48 | 3/8 | 5/8 | 8/8 |
| mixed | 16 | baseline | -15.28 | 7/8 | 7/8 | 7/8 |
| mixed | 16 | sqlite | +77.16 | 0/8 | 8/8 | 8/8 |
| batch | 16 | baseline | +197.85 | 1/3 | 2/3 | 2/3 |

[Verified summary](summary.json) ·
[Raw results, build log, binary identities and replay scripts](raw-results.tar.gz)

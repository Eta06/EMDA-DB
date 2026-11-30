# Short inline keys during KV batch preparation

This follow-up isolates one part of the
[short-key commit experiment](../2026-11-30-kv-commit-inline-keys/README.md).
It prepares batch update keys in the existing `LiveKey` representation
so keys up to 15 bytes need no heap buffer between encoding and index
publication. The ordinary single-key submission queue follows the
baseline code. Both builds independently sync the log and commit
boundary before publishing writes.

Both EMDA builds use the preallocated embedded Store on Pi 5 NVMe
ext4 with CPUs 0–1. SQLite 3.54.1 uses WAL/FULL and a 15-second busy
timeout. Five rotated rounds at each client count wrote 1,000 keys
per client with immediate readback. Three alternating batch rounds
wrote 4,096,000 keys per case, in 1,000-key atomic requests and with
sixteen clients. All 51 cases verified **24,876,000 exact key/value
pairs** after reopening, with zero retries. The candidate passed 61
targeted Linux tests and warnings-denied Clippy on macOS.

At 4,096,000 keys, throughput rose **5.1%**, from 786,004 to 826,287
keys/s. Process CPU fell **5.3%**, from 7.681 to 7.275 seconds, and
peak RSS rose **9.2%**, from 374.05 to 408.42 MiB. The candidate led
paired batch p50 and completion in three of three rounds.

The candidate beat SQLite's three-client write median in three of
five rounds. It lost all five sixteen-client write medians to both
SQLite and the current EMDA control. The paired median regression
against EMDA was **45.06 µs**, and the paired completion regression
was **54.58 ms**. This run does not attribute the single-key timing
differences to a specific instruction or filesystem event. The
tree keeps the EMDA control. The measured patch is in the raw archive.

## Latency and resources

Percentiles pool request samples. Wall time, throughput, CPU and
RSS use per-run medians. CPU and RSS cover setup through verification.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 475.87 / 524.02 / 1,157.22 | 1.39 / 2.26 / 3.59 | 483.34 | 2,069 | 0.038 | 2.97 |
| mixed | 1 | candidate | 486.83 / 586.68 / 629.53 | 1.98 / 7.78 / 9.17 | 497.89 | 2,008 | 0.052 | 2.97 |
| mixed | 1 | sqlite | 1,103.05 / 1,309.46 / 1,971.64 | 6.00 / 18.94 / 23.94 | 1,021.26 | 979 | 0.055 | 4.38 |
| mixed | 3 | baseline | 490.87 / 513.09 / 649.03 | 1.43 / 1.83 / 4.78 | 495.54 | 6,054 | 0.065 | 3.50 |
| mixed | 3 | candidate | 489.61 / 510.13 / 699.72 | 1.46 / 1.83 / 4.39 | 498.64 | 6,016 | 0.065 | 3.48 |
| mixed | 3 | sqlite | 505.48 / 1,185.33 / 1,510.76 | 4.41 / 19.07 / 23.11 | 2,283.69 | 1,314 | 0.157 | 5.06 |
| mixed | 16 | baseline | 549.15 / 602.13 / 632.91 | 1.31 / 16.20 / 33.52 | 560.91 | 28,525 | 0.184 | 7.17 |
| mixed | 16 | candidate | 579.42 / 862.61 / 2,437.42 | 1.52 / 7.37 / 36.98 | 613.08 | 26,098 | 0.251 | 7.66 |
| mixed | 16 | sqlite | 462.22 / 1,128.18 / 1,392.64 | 4.39 / 16.33 / 22.30 | 10,240.59 | 1,562 | 0.629 | 9.62 |
| batch | 16 | baseline | 20,022.53 / 26,487.53 / 31,612.71 | — | 5,211.17 | 786,004 | 7.681 | 374.05 |
| batch | 16 | candidate | 18,938.23 / 24,871.59 / 30,202.21 | — | 4,957.12 | 826,287 | 7.275 | 408.42 |

| Workload | Clients | Opponent | Median p50 delta (µs) | p50 wins | p99 wins | Completion wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | +13.50 | 1/5 | 1/5 | 1/5 |
| mixed | 1 | sqlite | -622.33 | 5/5 | 5/5 | 5/5 |
| mixed | 3 | baseline | -4.76 | 4/5 | 2/5 | 3/5 |
| mixed | 3 | sqlite | -35.56 | 3/5 | 5/5 | 5/5 |
| mixed | 16 | baseline | +45.06 | 0/5 | 0/5 | 0/5 |
| mixed | 16 | sqlite | +126.83 | 0/5 | 3/5 | 5/5 |
| batch | 16 | baseline | -1,217.42 | 3/3 | 2/3 | 3/3 |

[Verified summary](summary.json) ·
[Raw samples, candidate patch, test log and runner](raw-results.tar.gz)

# Compact KV indexes on the default Store path

This AtlasServer x86-64 VM run reuses the three release executables
from the [preallocated x86 comparison](../2026-11-30-kv-x86-index-scale/README.md).
All cases open the default Store through `Store::open`. The compact
build packs value locations. The boxed build also packs immutable keys
in the ordered index. The binaries retain the same on-disk format
and synchronization policy for the selected backend.

The embedded fixture ran on CPUs 0–1 with ext4 on virtio storage.
Mixed clients each write and immediately read 1,000 keys. The batch
fixtures use groups of 1,000 keys and reach 1,024,000 and 4,096,000
keys per case. All **75 cases verified 46,494,000 exact key/value
pairs** after reopening. Process CPU and RSS include setup and reopen.

At 4,096,000 keys, peak RSS fell from 621.70 MiB to 553.07 MiB
(compact) and 496.78 MiB (boxed). Both builds lengthened the
completion window and increased write p99 in all three paired
rounds. At 1,024,000 keys compact improved p50, p99 and completion
in all three rounds. Both builds also increased mixed write p99
at sixteen clients. The memory savings therefore come with
measured latency regressions on the default Store path.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | control | 0.951 / 1.302 / 1.911 | 982.51 | 1,018 | 0.086 | 3.55 |
| mixed | 1 | compact | 0.969 / 1.524 / 2.352 | 992.69 | 1,007 | 0.096 | 3.55 |
| mixed | 1 | boxed | 1.001 / 1.606 / 2.584 | 1,049.24 | 953 | 0.095 | 3.57 |
| mixed | 3 | control | 0.967 / 1.364 / 2.113 | 1,063.49 | 2,821 | 0.145 | 4.32 |
| mixed | 3 | compact | 0.946 / 1.307 / 2.005 | 996.23 | 3,011 | 0.146 | 4.27 |
| mixed | 3 | boxed | 0.948 / 1.288 / 1.960 | 986.84 | 3,040 | 0.132 | 4.11 |
| mixed | 16 | control | 1.034 / 2.024 / 2.484 | 1,173.40 | 13,636 | 0.351 | 9.20 |
| mixed | 16 | compact | 1.046 / 2.114 / 2.772 | 1,251.13 | 12,788 | 0.373 | 8.77 |
| mixed | 16 | boxed | 1.093 / 2.351 / 3.310 | 1,223.54 | 13,077 | 0.384 | 8.35 |
| batch-1m | 16 | control | 26.021 / 40.258 / 45.462 | 1,661.86 | 616,176 | 3.402 | 166.08 |
| batch-1m | 16 | compact | 23.613 / 30.792 / 35.237 | 1,545.80 | 662,441 | 3.275 | 144.04 |
| batch-1m | 16 | boxed | 23.025 / 30.824 / 37.237 | 1,487.08 | 688,598 | 3.081 | 127.45 |
| batch-4m | 16 | control | 26.367 / 35.796 / 41.809 | 6,764.63 | 605,503 | 13.543 | 621.70 |
| batch-4m | 16 | compact | 26.984 / 38.580 / 48.191 | 6,795.49 | 602,753 | 13.618 | 553.07 |
| batch-4m | 16 | boxed | 26.895 / 40.006 / 47.385 | 6,793.32 | 602,945 | 13.612 | 496.78 |

| Workload | Clients | Build | p50 wins | p99 wins | Completion wins |
| --- | ---: | --- | ---: | ---: | ---: |
| mixed | 1 | compact | 3/5 | 3/5 | 3/5 |
| mixed | 1 | boxed | 2/5 | 1/5 | 2/5 |
| mixed | 3 | compact | 4/7 | 4/7 | 4/7 |
| mixed | 3 | boxed | 5/7 | 4/7 | 6/7 |
| mixed | 16 | compact | 3/7 | 2/7 | 2/7 |
| mixed | 16 | boxed | 2/7 | 2/7 | 1/7 |
| batch-1m | 16 | compact | 3/3 | 3/3 | 3/3 |
| batch-1m | 16 | boxed | 2/3 | 2/3 | 2/3 |
| batch-4m | 16 | compact | 1/3 | 0/3 | 0/3 |
| batch-4m | 16 | boxed | 1/3 | 0/3 | 0/3 |

[Summary](summary.json) includes read latency, paired wins and binary
fingerprints. The [raw archive](raw-results.tar.gz) contains the
driver, run log, verification script and all request samples.

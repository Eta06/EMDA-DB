# Reuse encoded batch locations on the current KV engine

This comparison applies only the batch preparation change to
revision `16ce3826`. The candidate uses child offsets and
lengths from the local encoder to prepare checked index
updates in memory. Replay keeps its existing parser and checksum
validation. Both builds use the same independent commit marker,
file synchronization, and durable format. This comparison
uses the engine's ordinary index type without the experimental
compact layout in the earlier Atlas and Pi trials.

AydinServer ran x86-64 ext4 on both vCPUs. Five alternating
rounds measured mixed single-key writes with immediate readback
and 2,048,000 keys in atomic groups of 1,000. All 30 cases
verified 20,670,000 exact reopened pairs. Warnings-denied
all-target Clippy and 86 checks passed, including log replay,
atomic batches, read-set isolation and witness recovery. CPU
and peak RSS cover setup through verification.

| Workload | Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | baseline | 562.99 / 2,307.19 / 9,790.64 | 2.96 / 7.22 / 14.29 | 655.26 | 4,578 | 0.163 | 4.10 |
| mixed | 3 | candidate | 585.69 / 1,337.28 / 3,911.06 | 3.20 / 7.88 / 14.68 | 697.77 | 4,299 | 0.172 | 4.10 |
| mixed | 16 | baseline | 2,616.96 / 5,094.99 / 9,925.58 | 1.94 / 6.74 / 15.13 | 3,180.91 | 5,030 | 0.402 | 9.23 |
| mixed | 16 | candidate | 2,632.61 / 5,128.88 / 9,838.61 | 1.84 / 6.06 / 14.27 | 3,311.73 | 4,831 | 0.394 | 9.23 |
| batch-2m | 16 | baseline | 40,181.10 / 69,070.23 / 106,895.29 | — | 5,100.32 | 401,543 | 3.854 | 353.63 |
| batch-2m | 16 | candidate | 39,646.80 / 57,729.59 / 79,485.79 | — | 5,116.05 | 400,309 | 3.913 | 321.98 |

| Workload | Clients | Candidate against | p50 wins | p99 wins | Completion wins | CPU wins | Peak RSS wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 3 | baseline | 1/5 | 1/5 | 1/5 | 1/5 | 2/5 |
| mixed | 16 | baseline | 3/5 | 3/5 | 3/5 | 3/5 | 4/5 |
| batch-2m | 16 | baseline | 2/5 | 2/5 | 3/5 | 2/5 | 4/5 |

At 2,048,000 keys, pooled batch p99 fell from 106.90 to 79.49 ms
and median peak process RSS from 353.63 to 321.98 MiB. The
candidate used less peak RSS in four of five pairs. It won
only two paired write p50s and two paired p99s. Median wall
was 5.10 s for baseline and 5.12 s for candidate. The mixed
single-key controls also moved despite exercising no batch
preparation. This run does not establish a robust throughput
gain for the production patch.

The initial build stopped because Aydin could not resolve the
Rust component host. The rerun used the pinned official Clippy
archive with a matching SHA-256. The next runs exposed a
test-only checksum field and missing tracked fuzz fixtures.
After those corrections the full check and timed matrix ran.
Earlier logs are retained with the successful run.

[Summary and paired deltas](summary.json) · [Raw results and patch](raw-results.tar.gz)

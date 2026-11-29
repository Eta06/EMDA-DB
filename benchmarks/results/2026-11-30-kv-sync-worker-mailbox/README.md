# Shared-state handoff for the durable KV sync worker

The prototype replaces the worker's request and result channels
with a mutex and condition variable. The calling thread still
synchronizes the boundary while the worker synchronizes the log.
The result of each sync is required before publication. The atlas
run used the prior reference binary, the prototype with its channel
path, and the same prototype with the shared-state path.

There were six rotated rounds per client count. Each mixed
client wrote and immediately read 1,000 distinct keys. In the
batch case each of 16 clients submitted 1,000 keys atomically.
All 72 cases verified 648,000 exact pairs after reopening.
Embedded calls ran on CPUs 0–1 on x86 Linux ext4 virtio storage.
CPU and peak RSS cover each entire process.

| Workload | Clients | Mode | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Completion (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | current | 0.402 / 0.508 / 0.619 | 2.9 / 7.2 / 12.3 | 418.90 | 2,387 | 0.067 | 3.68 |
| mixed | 1 | channel | 0.388 / 0.499 / 0.621 | 2.7 / 6.8 / 11.2 | 402.87 | 2,482 | 0.063 | 3.67 |
| mixed | 1 | mailbox | 0.395 / 0.521 / 0.668 | 2.8 / 7.2 / 12.3 | 429.45 | 2,329 | 0.068 | 3.69 |
| mixed | 3 | current | 0.459 / 0.597 / 0.731 | 2.4 / 5.7 / 10.0 | 485.66 | 6,177 | 0.126 | 4.44 |
| mixed | 3 | channel | 0.452 / 0.595 / 0.767 | 2.4 / 5.6 / 9.1 | 473.16 | 6,340 | 0.118 | 4.44 |
| mixed | 3 | mailbox | 0.462 / 0.593 / 0.714 | 2.6 / 5.6 / 9.9 | 485.60 | 6,178 | 0.123 | 4.42 |
| mixed | 16 | current | 0.590 / 1.136 / 1.427 | 1.3 / 5.3 / 18.2 | 647.28 | 24,719 | 0.312 | 9.48 |
| mixed | 16 | channel | 0.597 / 1.160 / 1.437 | 1.3 / 5.7 / 19.4 | 666.22 | 24,016 | 0.326 | 9.48 |
| mixed | 16 | mailbox | 0.579 / 1.128 / 1.358 | 1.3 / 5.3 / 17.4 | 646.08 | 24,765 | 0.319 | 9.58 |
| batch | 16 | current | 15.437 / 20.211 / 23.486 | — | 21.21 | 754,483 | 0.048 | 10.10 |
| batch | 16 | channel | 13.976 / 20.268 / 20.517 | — | 19.53 | 819,252 | 0.047 | 9.98 |
| batch | 16 | mailbox | 14.413 / 20.945 / 21.370 | — | 20.01 | 799,735 | 0.047 | 9.95 |


The 16-client mixed case reduced the pooled median from 0.590
to 0.579 ms relative to the reference. It won three of six
paired rounds each on p50, p99 and completion. The three-client
pooled median rose from 0.459 to 0.462 ms, and the single-client
p99 rose from 0.619 to 0.668 ms. The paired results do not support
adopting the handoff change.

The prototype passed 19 preallocated-log, atomic batch and read-set
tests with the shared-state path enabled. [Summary](summary.json)
includes paired wins and extreme percentiles. The
[raw archive](raw-results.tar.gz) retains all samples and build inputs.

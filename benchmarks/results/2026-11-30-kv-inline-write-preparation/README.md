# Inline write preparation on Linux x86

This experiment uses inline buffers for a request's first pending
key change and for groups of at most sixteen value locations,
I/O slices, and batch-publication update slots. Larger groups and
atomic batches may still use heap storage. Both binaries synchronize
the same preallocated log and boundary before index publication
and acknowledgement. The only dependency change is direct use of
the already locked smallvec 1.16.4.

The control and candidate were built in separate Cargo targets
using base `297307e6`. The embedded write fixture ran on the same
two-vCPU ext4 VM as the earlier
[wake trials](../2026-11-30-kv-linux-x86-wake-pilot/README.md).
The mixed workload writes and immediately reads 1,000 keys per
client. The batch workload commits all 1,000 keys in one atomic
operation per client. Six alternating control/candidate rounds
per cell verified 468,000 exact pairs across 60 reopens. CPU and
RSS cover each whole process.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Completion (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | control | 0.501 / 1.139 / 3.858 | 3.1 / 9.3 / 17.1 | 581.12 | 1,721 | 0.103 | 3.44 |
| mixed | 1 | candidate | 0.503 / 0.644 / 1.569 | 3.1 / 7.8 / 14.9 | 592.16 | 1,689 | 0.107 | 3.44 |
| mixed | 3 | control | 0.531 / 2.492 / 9.812 | 2.7 / 5.8 / 12.9 | 620.84 | 4,832 | 0.145 | 4.20 |
| mixed | 3 | candidate | 0.535 / 0.829 / 5.618 | 2.8 / 5.4 / 9.8 | 613.57 | 4,889 | 0.142 | 4.18 |
| mixed | 16 | control | 2.618 / 4.553 / 7.706 | 1.6 / 5.2 / 9.2 | 3058.06 | 5,232 | 0.330 | 9.14 |
| mixed | 16 | candidate | 2.585 / 4.714 / 9.803 | 1.6 / 5.6 / 9.9 | 3057.94 | 5,232 | 0.333 | 9.13 |
| batch | 3 | control | 6.747 / 7.991 / 7.991 | — | 7.11 | 422,145 | 0.013 | 4.77 |
| batch | 3 | candidate | 7.037 / 9.153 / 9.153 | — | 7.24 | 414,322 | 0.013 | 4.71 |
| batch | 16 | control | 22.209 / 52.438 / 52.596 | — | 22.71 | 704,470 | 0.036 | 9.40 |
| batch | 16 | candidate | 22.255 / 24.479 / 24.594 | — | 22.76 | 702,981 | 0.037 | 9.44 |


The candidate increased the three-client mixed write median, and
the sixteen-client mixed p99 rose from 7.706 to 9.803 ms. The
sixteen-client whole-window medians were essentially equal. One
slow control round dominated the sixteen-client batch tail. CPU
and peak RSS did not establish a consistent improvement. The
experiment stays out of the engine.

The candidate also passed eight atomic-batch tests, four
preallocated-log tests, and seven read-set transaction tests.
The [raw archive](raw-results.tar.gz) includes request samples,
isolated build logs, and exact source generation.

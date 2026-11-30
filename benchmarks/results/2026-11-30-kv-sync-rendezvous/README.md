# Align the two independent durable KV sync calls

This file-level probe used Pi 5 NVMe ext4 and two independent
initialized files on separate inodes. It wrote the log records
and commit boundary before dispatching either fdatasync. Each
iteration waited for both calls to return successfully. The
unspecialized run permits both threads on CPUs 0–1. The pinned
run assigns one CPU to each thread. The two gated modes then
schedule both calls for the same future monotonic timestamp,
10 or 25 µs after dispatch. The measured start skew is between
userspace timestamps immediately before those calls.

Eight rotated rounds per group size ran 1,000 groups per case.
All **64 cases verified 608,000 log records and 64 final
boundaries** exactly after reopening both files. CPU and RSS
cover setup through verification. Device flush counts include
setup and can include unrelated I/O.

At sixteen records, the 10 µs gate reduced median start skew
from 2.741 µs to 0.018 µs versus pinned. Median device flushes
stayed at 2,002. Its paired write-and-sync p50 improved by
5.45 µs, while the pooled p50 was essentially unchanged and
process CPU rose from 49.16 to 58.02 ms. The 25 µs gate raised
the paired median at both group sizes. The test gives no
evidence that simply aligning the system call starts combines
their device flushes. It measures raw file operations and clean
reopen. The engine keeps its existing sync dispatch.

| Records/group | Mode | Write and sync p50 / p95 / p99 (µs) | Start skew p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | RSS (KiB) | Flushes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | parallel | 466.685 / 500.740 / 539.167 | 2.648 / 5.815 / 8.352 | 471.85 | 6,358 | 32.64 | 544 | 2,002 |
| 3 | pinned | 461.167 / 480.426 / 499.852 | 2.593 / 3.574 / 4.666 | 477.05 | 6,289 | 32.48 | 544 | 2,002 |
| 3 | gate10 | 467.759 / 522.704 / 834.833 | 0.018 / 0.445 / 4.648 | 479.30 | 6,259 | 44.88 | 544 | 2,002 |
| 3 | gate25 | 484.074 / 520.111 / 796.037 | 0.018 / 0.019 / 0.019 | 493.73 | 6,076 | 75.39 | 544 | 2,002 |
| 16 | parallel | 469.870 / 513.871 / 770.315 | 2.704 / 9.426 / 17.407 | 472.31 | 33,876 | 38.98 | 544 | 2,002 |
| 16 | pinned | 474.204 / 501.908 / 548.704 | 2.741 / 4.889 / 7.519 | 483.05 | 33,123 | 49.16 | 800 | 2,002 |
| 16 | gate10 | 474.370 / 498.334 / 509.666 | 0.018 / 0.037 / 0.037 | 481.49 | 33,230 | 58.02 | 1056 | 2,002 |
| 16 | gate25 | 488.389 / 518.575 / 898.481 | 0.018 / 0.019 / 0.037 | 499.11 | 32,057 | 84.49 | 1056 | 2,002 |

| Records/group | Mode | Against | Paired p50 change (µs) | p50 wins | p99 wins | Completion wins |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | pinned | parallel | -9.20 | 6/8 | 4/8 | 5/8 |
| 3 | gate10 | pinned | +8.10 | 2/8 | 1/8 | 1/8 |
| 3 | gate25 | pinned | +20.05 | 0/8 | 2/8 | 2/8 |
| 16 | pinned | parallel | +1.57 | 3/8 | 3/8 | 2/8 |
| 16 | gate10 | pinned | -5.45 | 5/8 | 4/8 | 5/8 |
| 16 | gate25 | pinned | +8.94 | 1/8 | 1/8 | 1/8 |

[Verified measurements](summary.json) ·
[Exact samples, probe and replay commands](raw-results.tar.gz).

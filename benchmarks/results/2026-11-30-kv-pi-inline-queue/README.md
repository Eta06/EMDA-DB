# Inline KV keys in the Pi 5 commit queue

The inline build embeds keys of up to 15 bytes in the ordered live
index. The pending build uses the same representation in queued
records and pending-write validation. Both retain bytewise ordering,
the existing on-disk format, and both independent file syncs before
publication and acknowledgement.

The mixed fixture performed 1,000 durable single-key writes and
immediate reads per client. The batch fixture wrote 4,096,000 keys
in atomic groups of 1,000. All 72 embedded cases on Pi 5 NVMe ext4
verified **37,284,000 exact key/value pairs** on reopen. The fixture
ran on CPUs 0–1. CPU and peak RSS include setup through reopen.
The two builds passed 42 tests each and warnings-denied Clippy.
The first queue build failed in a test helper that still used a
vector key. The corrected helper passed before timing began.

At three clients, the pending build reduced write p99 from 1.397
to 0.520 ms and completion from 524.79 to 490.17 ms. It led the
control in five of seven write-median rounds and six of seven
completion rounds. At sixteen clients, inline alone improved
write p99 from 1.231 to 0.641 ms and pending rose to 1.637 ms.
Both candidates lost all three 4,096,000-key batch rounds on
completion. Inline reduced peak RSS from 588.25 to 367.66 MiB
and pending reached 380.84 MiB. The queue candidate remains
experimental pending a pinned competitor recheck.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | control | 0.479 / 0.507 / 0.521 | 1.48 / 2.26 / 3.33 | 482.67 | 2,072 | 0.039 | 3.08 |
| mixed | 1 | inline | 0.480 / 0.587 / 0.627 | 1.89 / 6.94 / 9.05 | 490.78 | 2,038 | 0.056 | 3.00 |
| mixed | 1 | pending | 0.485 / 0.558 / 0.905 | 1.96 / 7.85 / 9.26 | 503.91 | 1,984 | 0.054 | 3.00 |
| mixed | 3 | control | 0.493 / 0.637 / 1.397 | 1.54 / 5.63 / 9.46 | 524.79 | 5,717 | 0.077 | 3.72 |
| mixed | 3 | inline | 0.487 / 0.608 / 0.708 | 1.48 / 5.18 / 7.09 | 505.98 | 5,929 | 0.066 | 3.53 |
| mixed | 3 | pending | 0.485 / 0.504 / 0.520 | 1.46 / 1.76 / 2.28 | 490.17 | 6,120 | 0.065 | 3.50 |
| mixed | 16 | control | 0.558 / 0.696 / 1.231 | 1.37 / 15.78 / 35.48 | 567.79 | 28,180 | 0.200 | 9.12 |
| mixed | 16 | inline | 0.552 / 0.606 / 0.641 | 1.31 / 17.30 / 34.09 | 572.70 | 27,938 | 0.191 | 7.12 |
| mixed | 16 | pending | 0.558 / 0.767 / 1.637 | 1.35 / 10.39 / 32.43 | 569.74 | 28,083 | 0.195 | 6.77 |
| batch-4m | 16 | control | 24.280 / 33.181 / 41.004 | — | 6,296.84 | 650,485 | 11.264 | 588.25 |
| batch-4m | 16 | inline | 25.999 / 33.932 / 42.199 | — | 6,597.71 | 620,822 | 11.938 | 367.66 |
| batch-4m | 16 | pending | 25.495 / 33.045 / 39.581 | — | 6,606.37 | 620,008 | 11.830 | 380.84 |

| Workload | Clients | Build | Control | Write p50 wins | Write p99 wins | Wall wins | Peak RSS wins |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | inline | control | 4/7 | 1/7 | 2/7 | 7/7 |
| mixed | 1 | pending | control | 4/7 | 1/7 | 1/7 | 7/7 |
| mixed | 1 | pending | inline | 2/7 | 2/7 | 2/7 | 1/7 |
| mixed | 3 | inline | control | 3/7 | 4/7 | 3/7 | 7/7 |
| mixed | 3 | pending | control | 5/7 | 5/7 | 6/7 | 7/7 |
| mixed | 3 | pending | inline | 5/7 | 5/7 | 6/7 | 4/7 |
| mixed | 16 | inline | control | 5/7 | 5/7 | 4/7 | 7/7 |
| mixed | 16 | pending | control | 4/7 | 3/7 | 4/7 | 7/7 |
| mixed | 16 | pending | inline | 4/7 | 2/7 | 3/7 | 4/7 |
| batch-4m | 16 | inline | control | 0/3 | 2/3 | 0/3 | 3/3 |
| batch-4m | 16 | pending | control | 0/3 | 2/3 | 0/3 | 3/3 |
| batch-4m | 16 | pending | inline | 1/3 | 3/3 | 1/3 | 1/3 |

[Summary](summary.json) includes all read percentiles, resource
measurements and settings. The [raw archive](raw-results.tar.gz)
contains the source recipes, benchmark samples, fingerprints,
and the build log with the failed and successful attempts.

# Verify complete batch children in one recovery chunk

This AtlasServer x86-64 ext4 comparison uses two CPUs and both
embedded Store paths. The candidate verifies a complete DB02
child already present in the recovery buffer using one contiguous
checksum and derives its value location directly. It retains the
streaming parser for children spanning buffers, and the outer
checksum and validation order remain in place. The candidate
also uses the existing IEEE CRC-32 helper for record and boundary
writes. On x86-64 the helper delegates to the existing CRC library.
Encoded bytes, commit syncs and isolation use the same rules.

Five rotations at one, three and sixteen clients wrote and read
1,000 distinct keys per client. Three rotations per Store wrote
4,096,000 keys in groups of 1,000 at sixteen clients. **All 72 cases
verified 49,552,000 exact pairs**. All-target warnings-denied Clippy
and 69 tests passed, including the differential malformed-batch
and split-input tests, retained-format fixtures and V2/V3 corpus.

The candidate led reopen and full verification in all three
large cases per Store. Median default Store reopen and verification
fell from 6.784 to 6.126 s, and preallocated Store fell from 6.332
to 5.909 s. Default Store full-process CPU fell from 14.513 to
13.776 s. Preallocated write throughput was effectively flat.
Its pooled large-batch p99 rose from 40.086 to 43.998 ms, and
median peak RSS through reopen rose from 614.71 to 663.15 MiB.
Readback timing includes reopening after the write phase and
then checking every key and value.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Write window (ms) | Keys/s | CPU (s) | Peak RSS before reopen / total (MiB) | Reopen and verify (ms) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 0.703 / 0.970 / 1.205 | 3.38 / 9.09 / 13.47 | 712.05 | 1,404 | 0.063 | 3.45 / 3.65 | 0.92 |
| standard-mixed | 1 | candidate | 0.703 / 0.945 / 1.191 | 3.57 / 9.14 / 14.19 | 698.45 | 1,432 | 0.066 | 3.36 / 3.56 | 0.92 |
| standard-mixed | 3 | control | 0.923 / 1.334 / 1.873 | 3.79 / 9.11 / 14.17 | 966.10 | 3,105 | 0.133 | 3.94 / 4.42 | 2.96 |
| standard-mixed | 3 | candidate | 0.891 / 1.165 / 1.599 | 3.64 / 8.34 / 12.49 | 938.22 | 3,198 | 0.127 | 3.95 / 4.43 | 2.82 |
| standard-mixed | 16 | control | 1.160 / 3.263 / 5.447 | 1.95 / 8.72 / 23.55 | 1,296.07 | 12,345 | 0.380 | 7.08 / 9.18 | 21.10 |
| standard-mixed | 16 | candidate | 1.049 / 2.912 / 4.471 | 1.78 / 8.14 / 21.31 | 1,109.33 | 14,423 | 0.342 | 7.09 / 9.21 | 19.11 |
| standard-batch-4m | 16 | control | 26.507 / 40.138 / 55.279 | — | 6,686.28 | 612,598 | 14.513 | 512.18 / 689.93 | 6,784.25 |
| standard-batch-4m | 16 | candidate | 25.265 / 34.070 / 49.936 | — | 6,719.19 | 609,598 | 13.776 | 509.36 / 603.00 | 6,125.82 |
| preallocated-mixed | 1 | control | 0.497 / 0.662 / 1.186 | 4.04 / 11.38 / 18.80 | 528.83 | 1,891 | 0.084 | 3.40 / 3.60 | 3.43 |
| preallocated-mixed | 1 | candidate | 0.497 / 0.733 / 1.424 | 4.05 / 15.31 / 21.67 | 506.24 | 1,975 | 0.088 | 3.41 / 3.61 | 3.68 |
| preallocated-mixed | 3 | control | 0.551 / 0.744 / 1.172 | 3.47 / 8.12 / 15.86 | 584.60 | 5,132 | 0.151 | 3.90 / 4.39 | 5.34 |
| preallocated-mixed | 3 | candidate | 0.552 / 0.769 / 1.110 | 3.62 / 8.12 / 16.32 | 568.63 | 5,276 | 0.150 | 4.03 / 4.48 | 5.18 |
| preallocated-mixed | 16 | control | 0.729 / 1.518 / 1.861 | 1.88 / 7.67 / 26.42 | 830.51 | 19,265 | 0.423 | 7.98 / 9.55 | 23.81 |
| preallocated-mixed | 16 | candidate | 0.744 / 1.504 / 1.762 | 1.90 / 7.46 / 25.98 | 830.00 | 19,277 | 0.417 | 7.99 / 9.49 | 24.14 |
| preallocated-batch-4m | 16 | control | 24.813 / 33.660 / 40.086 | — | 6,180.68 | 662,710 | 13.562 | 509.05 / 614.71 | 6,331.98 |
| preallocated-batch-4m | 16 | candidate | 24.269 / 35.658 / 43.997 | — | 6,179.30 | 662,859 | 13.510 | 510.28 / 663.15 | 5,908.98 |

| Workload | Clients | Candidate p50 wins | Candidate p99 wins | Write completion wins | Reopen verification wins | Paired reopen change (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | 3/5 | 3/5 | 3/5 | 3/5 | -0.01 |
| standard-mixed | 3 | 5/5 | 4/5 | 5/5 | 3/5 | -0.16 |
| standard-mixed | 16 | 4/5 | 5/5 | 5/5 | 3/5 | -1.07 |
| standard-batch-4m | 16 | 2/3 | 1/3 | 1/3 | 3/3 | -572.00 |
| preallocated-mixed | 1 | 3/5 | 2/5 | 3/5 | 0/5 | +0.40 |
| preallocated-mixed | 3 | 2/5 | 2/5 | 2/5 | 3/5 | -0.30 |
| preallocated-mixed | 16 | 3/5 | 3/5 | 3/5 | 2/5 | +2.13 |
| preallocated-batch-4m | 16 | 2/3 | 2/3 | 2/3 | 3/3 | -319.54 |

[Verified Atlas results](atlas-summary.json) ·
[Raw Atlas matrix, source patch and runner](raw-atlas.tar.gz).

## Raspberry Pi 5 NVMe

The same source and fixture rotated on Pi 5 ARM64 with ext4 and
CPUs 0–1. All **72 cases verified 49,552,000 exact pairs**.
The candidate passed the same 69 log, atomic-batch, witness and
recovery checks as Atlas. Record and value checksums used the
short-slice hardware path on ARM64 where available.

At 4,096,000 keys, median reopen and full verification dropped
from 4.892 to 4.568 s in the default Store and from 4.882 to
4.655 s in preallocated Store. The candidate won all three
paired reopen measurements on both paths. Default Store batch
throughput rose 4.7%, with higher peak RSS through reopen.
Preallocated batch throughput moved from 675,993 to 674,654
keys/s and its pooled write p99 rose from 35.724 to 38.120 ms.
At sixteen clients, preallocated single-key pooled p50 fell
from 572.4 to 559.2 µs and p99 fell from 1,272.7 to 805.8 µs.
At three clients the pooled p50 stayed close and p95 increased.

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Write window (ms) | Keys/s | CPU (s) | Peak RSS before reopen / total (MiB) | Reopen and verify (ms) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | control | 1.065 / 1.127 / 1.384 | 1.83 / 3.00 / 5.17 | 1,077.77 | 928 | 0.040 | 2.77 / 2.97 | 0.95 |
| standard-mixed | 1 | candidate | 1.085 / 1.291 / 1.892 | 1.70 / 10.43 / 12.00 | 1,084.66 | 922 | 0.036 | 2.75 / 2.95 | 0.95 |
| standard-mixed | 3 | control | 1.117 / 1.361 / 2.292 | 1.55 / 5.68 / 11.52 | 1,144.05 | 2,622 | 0.063 | 3.27 / 3.73 | 3.19 |
| standard-mixed | 3 | candidate | 1.108 / 1.368 / 1.661 | 1.45 / 4.39 / 10.76 | 1,128.14 | 2,659 | 0.055 | 3.25 / 3.73 | 2.77 |
| standard-mixed | 16 | control | 1.187 / 1.544 / 3.004 | 1.31 / 2.61 / 5.91 | 1,218.54 | 13,131 | 0.196 | 6.58 / 8.73 | 18.54 |
| standard-mixed | 16 | candidate | 1.179 / 1.589 / 2.910 | 1.33 / 2.81 / 6.11 | 1,221.57 | 13,098 | 0.201 | 6.59 / 8.75 | 18.88 |
| standard-batch-4m | 16 | control | 23.165 / 30.750 / 38.440 | — | 5,866.89 | 698,155 | 11.167 | 508.34 / 647.03 | 4,891.89 |
| standard-batch-4m | 16 | candidate | 22.320 / 28.536 / 35.833 | — | 5,604.77 | 730,806 | 10.586 | 508.22 / 717.25 | 4,568.27 |
| preallocated-mixed | 1 | control | 0.480 / 0.558 / 0.607 | 1.28 / 8.15 / 9.50 | 485.85 | 2,058 | 0.038 | 2.86 / 3.06 | 3.35 |
| preallocated-mixed | 1 | candidate | 0.476 / 0.507 / 0.558 | 1.37 / 2.61 / 3.83 | 480.10 | 2,083 | 0.039 | 2.88 / 3.08 | 3.24 |
| preallocated-mixed | 3 | control | 0.492 / 0.525 / 0.913 | 1.54 / 2.37 / 4.68 | 508.03 | 5,905 | 0.066 | 3.39 / 3.88 | 5.07 |
| preallocated-mixed | 3 | candidate | 0.492 / 0.624 / 0.924 | 1.61 / 4.93 / 7.44 | 510.68 | 5,874 | 0.074 | 3.39 / 3.66 | 5.81 |
| preallocated-mixed | 16 | control | 0.572 / 0.681 / 1.273 | 1.46 / 7.50 / 38.57 | 584.64 | 27,367 | 0.222 | 6.91 / 9.06 | 26.45 |
| preallocated-mixed | 16 | candidate | 0.559 / 0.637 / 0.806 | 1.39 / 16.63 / 36.05 | 574.20 | 27,865 | 0.203 | 6.91 / 9.05 | 20.02 |
| preallocated-batch-4m | 16 | control | 23.772 / 28.966 / 35.724 | — | 6,059.23 | 675,993 | 11.203 | 510.03 / 603.70 | 4,882.45 |
| preallocated-batch-4m | 16 | candidate | 23.565 / 30.825 / 38.120 | — | 6,071.26 | 674,654 | 10.827 | 509.41 / 559.03 | 4,655.39 |

| Workload | Clients | Candidate p50 wins | Candidate p99 wins | Write completion wins | Reopen verification wins | Paired reopen change (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| standard-mixed | 1 | 0/5 | 1/5 | 1/5 | 3/5 | -0.02 |
| standard-mixed | 3 | 4/5 | 3/5 | 3/5 | 5/5 | -0.22 |
| standard-mixed | 16 | 4/5 | 3/5 | 3/5 | 1/5 | +0.56 |
| standard-batch-4m | 16 | 3/3 | 3/3 | 3/3 | 3/3 | -323.63 |
| preallocated-mixed | 1 | 3/5 | 2/5 | 4/5 | 4/5 | -0.06 |
| preallocated-mixed | 3 | 1/5 | 2/5 | 1/5 | 3/5 | -0.00 |
| preallocated-mixed | 16 | 3/5 | 3/5 | 3/5 | 4/5 | -6.00 |
| preallocated-batch-4m | 16 | 3/3 | 1/3 | 2/3 | 3/3 | -245.07 |

[Verified Pi results](pi-summary.json) ·
[Raw Pi matrix and verification commands](raw-pi.tar.gz).

## Cross-version recovery

Independently built control and candidate binaries on AydinServer
opened each other's standard and preallocated stores in both
directions. They verified exact keys and values after an atomic
batch and again after appending a batch with deletes. The fixtures
include empty values and values of 65,535 to 65,537 bytes that
exercise recovery buffer boundaries. Both builds rejected copies
with a damaged child key in the acknowledged batch.

[Cross-version source and logs](raw-cross-open.tar.gz).

# Inline medium-length keys in the normal KV profile

The control was EMDA-DB v0.4.1 at `26bc919d`. Both candidates keep
the 24-byte `LiveKey` layout on the tested 64-bit targets and store
keys through 22 bytes directly in the index entry. The first uses
one inline representation. The second restores the original comparison
and byte layout for keys through 15 bytes and uses the wider
representation only for medium-length keys. Both keep the existing
log format and durable synchronization path.

AtlasServer used x86-64 ext4 on virtio storage and CPUs 0–1. Each
variant was compared with the same control binary in three alternating
rounds for each cell. Both use preallocated Store. Workloads use
permuted 8-byte or 16-byte keys and 64-byte values. Mixed clients
each perform 1,000 durable puts and immediately read the value.
The 4-million-key workload uses 16 clients and atomic batches of
1,000 keys. Each engine closes, reopens, and verifies every key
and value exactly. Each matrix verified 49,380,000 pairs over
36 cases. The raw archive has binary SHA-256 digests, samples,
the benchmark source and both candidate patches.

**Second variant.** At 4,096,000 16-byte keys, median peak RSS fell
from 743.66 to 453.86 MiB (39.0%). Throughput rose from 265,250 to
404,162 keys/s (52.4%). Reopen and verification fell from 18.224
to 11.112 seconds. All three paired runs improved on each of
these metrics. With 8-byte keys at the same scale, throughput
was effectively flat. Combined reopen and verification rose by
445 ms in the median pair and was slower in all three pairs.
In the 16-client mixed test with 16-byte keys, write p50 rose
from 650 to 672 µs while peak RSS fell from 8.58 to 7.57 MiB.

A separate Mac index-only probe used no log or sync. It confirmed
the 24-byte layout and reduced peak process RSS for 4 million
16- or 22-byte keys. Rust 1.85 Clippy and 30 targeted tests passed
locally for the second variant. These include ordered key behavior,
atomic batches, read-set validation, scans, checkpoint operations
and torn-tail recovery. The Atlas matrix compares EMDA builds.
The Pi 5 SQLite durability latency targets remain open.

CPU and peak RSS cover the full process, including exact verification.
The latency percentiles pool samples from the three rounds. Throughput
uses the median wall time of the write interval.

## First variant

| Workload | Clients | Change | Write p50 / p95 / p99 (ms) | Keys/s | CPU (s) | Peak RSS (MiB) | Reopen + verify (s) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| permuted-long-batch-4m | 16 | control | 64.080 / 87.552 / 97.146 | 255,351 | 41.147 | 735.54 | 19.343 |
| permuted-long-batch-4m | 16 | candidate | 44.331 / 65.547 / 75.897 | 367,715 | 25.308 | 466.20 | 12.174 |
| permuted-long-mixed | 3 | control | 0.548 / 0.742 / 0.941 | 4,964 | 0.141 | 4.26 | 0.005 |
| permuted-long-mixed | 3 | candidate | 0.539 / 0.713 / 0.861 | 5,629 | 0.137 | 4.07 | 0.005 |
| permuted-long-mixed | 16 | control | 0.706 / 1.433 / 1.721 | 20,020 | 0.392 | 8.69 | 0.022 |
| permuted-long-mixed | 16 | candidate | 0.669 / 1.357 / 1.666 | 20,991 | 0.359 | 7.63 | 0.016 |
| permuted-short-batch-4m | 16 | control | 38.488 / 50.957 / 58.347 | 413,787 | 21.829 | 464.07 | 9.996 |
| permuted-short-batch-4m | 16 | candidate | 41.083 / 57.748 / 67.552 | 388,826 | 23.391 | 472.53 | 11.156 |
| permuted-short-mixed | 3 | control | 0.511 / 0.677 / 0.960 | 5,581 | 0.138 | 4.20 | 0.004 |
| permuted-short-mixed | 3 | candidate | 0.510 / 0.678 / 0.805 | 5,557 | 0.134 | 4.05 | 0.004 |
| permuted-short-mixed | 16 | control | 0.662 / 1.359 / 1.664 | 21,069 | 0.361 | 7.66 | 0.013 |
| permuted-short-mixed | 16 | candidate | 0.643 / 1.289 / 1.574 | 22,144 | 0.351 | 7.65 | 0.016 |

## Second variant

| Workload | Clients | Change | Write p50 / p95 / p99 (ms) | Keys/s | CPU (s) | Peak RSS (MiB) | Reopen + verify (s) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| permuted-long-batch-4m | 16 | control | 59.656 / 83.006 / 93.226 | 265,250 | 38.917 | 743.66 | 18.224 |
| permuted-long-batch-4m | 16 | candidate | 38.935 / 54.186 / 61.965 | 404,162 | 23.136 | 453.86 | 11.112 |
| permuted-long-mixed | 3 | control | 0.567 / 0.785 / 1.249 | 4,694 | 0.169 | 4.36 | 0.005 |
| permuted-long-mixed | 3 | candidate | 0.524 / 0.670 / 0.913 | 5,435 | 0.140 | 4.09 | 0.004 |
| permuted-long-mixed | 16 | control | 0.650 / 1.321 / 1.610 | 22,187 | 0.350 | 8.58 | 0.022 |
| permuted-long-mixed | 16 | candidate | 0.672 / 1.395 / 1.757 | 21,981 | 0.337 | 7.57 | 0.015 |
| permuted-short-batch-4m | 16 | control | 39.272 / 55.549 / 64.160 | 391,934 | 22.445 | 445.78 | 10.515 |
| permuted-short-batch-4m | 16 | candidate | 40.915 / 56.103 / 62.145 | 391,628 | 23.536 | 447.96 | 10.980 |
| permuted-short-mixed | 3 | control | 0.536 / 0.731 / 1.100 | 5,438 | 0.137 | 4.18 | 0.004 |
| permuted-short-mixed | 3 | candidate | 0.523 / 0.724 / 1.211 | 5,171 | 0.146 | 4.09 | 0.005 |
| permuted-short-mixed | 16 | control | 0.689 / 1.388 / 1.692 | 20,065 | 0.367 | 7.52 | 0.015 |
| permuted-short-mixed | 16 | candidate | 0.671 / 1.350 / 1.707 | 20,894 | 0.360 | 7.62 | 0.015 |


[Raw measurements and reproducer](raw-results.tar.gz)

## Raspberry Pi 5 confirmation of the second variant

The preallocated EMDA builds use v0.4.1 and the second patch, with
two independent syncs. SQLite 3.54.1 uses WAL/FULL and a 15-second
busy timeout. Its binary SHA-256 matches the archived November
fixture. The amalgamation ZIP matches the publisher's SHA3-256.
All engines run embedded on native NVMe ext4 with CPUs 0–1.
Other host services remained running.

With 8-byte keys each of 3 and 16 clients writes and immediately
reads 1,000 distinct values in seven rotated rounds. The separate
batch fixture uses 4,096,000 permuted 16-byte keys, batches of 1,000
and 16 clients, with three alternating EMDA-only rounds. All 48
cases verified 24,975,000 exact reopened pairs. No SQLite attempt
timed out.

In the 16-byte batch fixture peak RSS fell **37.5%** and throughput
rose **33.1%**. The candidate won all three paired batch completion
and peak RSS comparisons. In the 8-byte fixture SQLite still
led the paired single-key write median by **1.53 µs** and **95.07 µs**
at three and sixteen clients. EMDA won all seven completion pairs
at each client count. The pooled three-client median favored
EMDA, while the round-by-round median difference favored SQLite.
The two paired latency targets therefore remain open.

| Key length / workload | Clients | Build | Write p50 / p95 / p99 (ms) | Keys/s | CPU (s) | Peak RSS (MiB) | Reopen + verify (s) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 8-byte point | 3 | control | 0.485 / 0.519 / 1.176 | 5,988 | 0.065 | 3.48 | 0.004 |
| 8-byte point | 3 | candidate | 0.484 / 0.509 / 0.538 | 6,083 | 0.065 | 3.50 | 0.004 |
| 8-byte point | 3 | sqlite | 0.504 / 1.264 / 1.734 | 1,255 | 0.150 | 5.06 | — |
| 8-byte point | 16 | control | 0.563 / 0.797 / 1.918 | 27,989 | 0.186 | 7.17 | 0.013 |
| 8-byte point | 16 | candidate | 0.556 / 0.636 / 0.909 | 28,040 | 0.187 | 6.78 | 0.014 |
| 8-byte point | 16 | sqlite | 0.463 / 1.131 / 1.455 | 1,560 | 0.606 | 10.14 | — |
| 16-byte batch | 16 | control | 50.791 / 76.863 / 98.586 | 315,690 | 28.813 | 720.70 | 12.692 |
| 16-byte batch | 16 | candidate | 36.484 / 57.033 / 71.190 | 420,162 | 18.928 | 450.38 | 8.307 |

[Pi raw measurements and reproducer](raw-pi-results.tar.gz).

## Main integration check, 2026-12-12

The source of LiveKey at v0.5.0 (ec51c284) matched control.rs byte for
byte. The second candidate was unchanged except for an additional
test exercising the representation boundaries and interior bytes.
On Apple M6, rustc 1.100.0, macOS 27.0, the isolated BTreeMap insertion
probe in raw-results.tar.gz gave these medians over three paired rounds
of four million keys. Each sample used a new process. Order was control
first, candidate first, then control first. Peak RSS covers the process.
This measures index construction only. It excludes persistence, synchronization,
verification, network traffic and server-side key prefixes.

| Key bytes | Insertion seconds, control / candidate | Peak RSS MiB, control / candidate |
| ---: | ---: | ---: |
| 8 | 0.280 / 0.264 | 251.88 / 251.88 |
| 16 | 0.465 / 0.299 | 313.17 / 251.88 |
| 22 | 0.470 / 0.302 | 374.42 / 251.86 |

[Raw samples](mac-index-recheck.log). Reproduce from this directory on macOS
with the following commands.

```sh
scratch=$(mktemp -d)
tar -xzf raw-results.tar.gz -C "$scratch" control.rs candidate-v2.rs index-v2.rs
cd "$scratch" || exit 1
rustc --edition 2024 -O index-v2.rs -o control
rustc --edition 2024 -O --cfg candidate index-v2.rs -o candidate
for round in 1 2 3; do
  for width in 8 16 22; do
    order="control candidate"
    if [ "$round" = 2 ]; then order="candidate control"; fi
    for variant in $order; do
      echo "$round $variant"
      /usr/bin/time -l "./$variant" "$width"
    done
  done
done
```

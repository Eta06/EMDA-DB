# Economy reads with a verified block cache

[Method and reproduction](METHOD.md) · [Decision criteria](criteria.txt) · [Recompute the tables](report.py)

**Keep the linked LRU in `cfd5fd81`.** Compared with `ffd23484`, the
default 8 MiB cache served the 64-key hot workload 14.3% faster in the
Linux VM and 12.7% faster on macOS. Four readers revisiting 192 different
blocks gained 31.9% and 43.2%, respectively. **Wide random reads under
a 64 MiB memory limit showed no reliable gain.**

These are embedded point reads of 64-byte values on one ARM64 Mac, with
Linux running as a guest. Both builds used the same 32 KiB blocks, data
and cache limits. Every timed GET checked the returned bytes. Cache hits,
misses and retained block bytes matched for each comparison. The two
platforms account for 154,080,000 timed reads in the primary runs.

## Default cache

Each row shows medians from 12 observations of each build and the number
of adjacent pairs in which the candidate was faster. The p99 columns
show the median of each run's 99th percentile in microseconds.

| Linux ARM64 VM | Base GET/s | New GET/s | Change | Wins / 12 | Base p99 µs | New p99 µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Wide random | 136,557 | 140,858 | +3.1% | 11 | 17.792 | 16.125 |
| Hot phase | 2,227,505 | 2,545,875 | +14.3% | 12 | 0.480 | 0.417 |
| 1 reader, 1 block | 3,718,769 | 3,794,835 | +2.0% | 12 | 0.333 | 0.292 |
| 1 reader, 64 blocks | 3,053,352 | 3,309,656 | +8.4% | 12 | 0.458 | 0.375 |
| 1 reader, 192 blocks | 2,744,644 | 3,194,676 | +16.4% | 12 | 0.459 | 0.417 |
| 4 readers, 1 block | 6,183,940 | 6,613,904 | +7.0% | 11 | 1.105 | 0.980 |
| 4 readers, 64 blocks | 3,378,066 | 4,203,520 | +24.4% | 12 | 7.583 | 5.312 |
| 4 readers, 192 blocks | 2,874,492 | 3,792,310 | +31.9% | 12 | 11.792 | 6.500 |

| macOS ARM64 | Base GET/s | New GET/s | Change | Wins / 12 | Base p99 µs | New p99 µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Wide random | 160,322 | 161,760 | +0.9% | 8 | 15.833 | 15.854 |
| Hot phase | 2,148,030 | 2,421,459 | +12.7% | 10 | 0.500 | 0.459 |
| 1 reader, 1 block | 3,177,496 | 3,187,529 | +0.3% | 8 | 0.375 | 0.375 |
| 1 reader, 64 blocks | 2,561,748 | 2,619,656 | +2.3% | 12 | 0.500 | 0.480 |
| 1 reader, 192 blocks | 2,410,120 | 2,578,655 | +7.0% | 10 | 0.542 | 0.500 |
| 4 readers, 1 block | 1,901,634 | 1,955,202 | +2.8% | 12 | 17.479 | 18.396 |
| 4 readers, 64 blocks | 1,830,716 | 2,384,234 | +30.2% | 12 | 13.875 | 5.396 |
| 4 readers, 192 blocks | 1,639,019 | 2,347,786 | +43.2% | 12 | 17.541 | 5.438 |

The wide phase repeats the warm-up sequence across 500,000 keys. The hot
phase visits 64 keys with 19,963 hits and 37 misses per 20,000 GETs.
The reader trials use one preloaded key per block, with all hits.
Raw runs cover the [Linux sweep](linux-cache.jsonl), [macOS sweep](mac-cache.jsonl),
[Linux readers](linux-hot.jsonl) and [macOS readers](mac-hot.jsonl).

## Limits and controls

- **Single-block contention.** On macOS, four readers saw a 5.25% rise
  in p99 in the primary comparison, with a slower tail in nine pairs.
  A [separate repeat](mac-hot-confirm.jsonl) across all six reader cases
  added 72,000,000 reads. The single-block p99 rose 1.6% with six losses
  and six wins. The 192-block throughput gain repeated at 42.8%.
- **Memory pressure.** The [Linux run](linux-64m.jsonl) used one million
  keys with 64 MiB and no swap. Both builds reached the limit without an
  OOM event. Wide throughput fell from 29,154 to 28,831 GET/s (−1.1%,
  six wins). The hot phase rose from 2,008,145 to 2,259,844 GET/s (+12.5%,
  12 wins). The fixture files were evicted before open. Opening the store
  can warm the guest cache before timing begins.
- **Other limits.** Disabling the cache changed median throughput by less
  than 0.6% across the sweep. With 32 MiB the wide workload fit in the
  cache and improved by 17.8% on Linux and 12.6% on macOS.

## CPU and memory costs

With four readers and 192 blocks, median process CPU time for 800,000
GETs fell from 852 to 766 ms on Linux and from 1,477 to 1,294 ms on macOS.
CPU includes opening the store and checking results. For the sweep as
a whole at 8 MiB, process CPU fell 3.4% on Linux and rose 2.6% on macOS.

A separate allocation count on [Linux](linux-allocation.txt) and
[macOS](mac-allocation.txt) cycled through 192 keys for 120,000 reads.
Both systems went from 139,592 to 120,000 allocation calls (−14.0%) and
from 11,676,768 to 7,680,000 requested bytes (−34.2%). The remaining
allocations correspond to the returned 64-byte values. A single key
showed no change in allocation calls or requested bytes.

At open, the new layout cost 96 bytes per index on Linux and 88 bytes
on macOS. After populating 192 blocks, the metadata above the block
payload fell from 18,536 to 11,912 bytes. Including open cost, net live
allocation savings were 6,528 and 6,536 bytes. These counters exclude
allocator overhead and cannot establish a change in process RSS.

## How we chose the implementation

The [Linux pilots](pilots.csv) include an early implementation that wrote
to the newest entry on every hit. Four readers on one key lost 6.5% and
6.6% throughput across two series, losing all 24 pairs. We rejected it.
Leaving that entry untouched recovered throughput, but its p99 still rose
from 1.083 to 1.250 µs across the 12-pair repeat. The selected implementation
also aligns the cache to 64 bytes. Pilot summaries remain separate from
the primary data. No primary or confirmation cell crossed the paired
regression limits.

The [cache tests](../../../src/checkpoint_view/cache_tests.rs) compare
eviction against an independent model, exercise concurrent resizing and
check that readers retain evicted blocks until their last reference drops.
They also exhaust the same logical read budget with a disabled cache,
an undersized cache and a cache that holds the block.
The [store tests](../../../src/checkpoint_store/tests/block_cache.rs)
check damage detection and cache retirement. See the
[validation record](VALIDATION.md) for build revisions and test coverage.

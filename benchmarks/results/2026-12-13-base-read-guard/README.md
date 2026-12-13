# Releasing checkpoint state before base index I/O

**Do not adopt B.** Shortening the state guard helped the warm Mac
control but increased both read and write p99 in five of six Linux
pairs at 64 MiB. Keep the existing state guard through index lookup.
At 256 MiB elapsed time decreased in five pairs, but median PUT p99
increased and its direction split evenly. Neither result isolates lock
overhead from storage or scheduling variability on the shared host.

## Linux x86-64

Atlas, two CPUs of quota, no swap, one million reclaimed keys, default
8 MiB cache. Each process starts with the fixture evicted. For each memory
limit we ran three ABBA cycles, with four readers and one writer. The
probe checked 384,000 GETs and 19,200 acknowledged writes on reopen over
the 24 trials. All matched. No OOMs or measured peaks over the limits.
The combined binary SHA-256 was
`80c3cd272a4a2d821ebbec3ca9d8c5724370bb3c3d1d883a61c8c66ce8708e0a`.

| MiB | Median per process | A | B | Change | Pairs with lower B |
|---:|---|---:|---:|---:|---:|
| 64 | Elapsed s | 1.0112 | 1.0433 | +3.17% | 2/6 |
| 64 | PUT p50 µs | 943.6 | 954.0 | +1.10% | 3/6 |
| 64 | PUT p99 µs | 1698.9 | 1960.2 | +15.38% | 1/6 |
| 64 | GET p50 µs | 206.0 | 206.8 | +0.42% | 3/6 |
| 64 | GET p99 µs | 470.5 | 514.0 | +9.25% | 1/6 |
| 256 | Elapsed s | 0.9029 | 0.8575 | −5.03% | 5/6 |
| 256 | PUT p50 µs | 901.0 | 837.0 | −7.10% | 5/6 |
| 256 | PUT p99 µs | 1467.6 | 1785.3 | +21.65% | 3/6 |
| 256 | GET p50 µs | 41.0 | 40.7 | −0.71% | 5/6 |
| 256 | GET p99 µs | 144.7 | 116.6 | −19.43% | 5/6 |

## What changed in the experiment

A is the point read in `580f9117`. It releases the state guard before
reading the log, after locating the value. B still resolves the overlay
and delta runs under that guard. On a suffix miss it captures the immutable
base and releases state before searching the index. A separate read guard
prevents checkpoint handoff from retiring that directory until lookup
finishes. Writers can update the overlay in the meantime. Both variants
retain admission through the log read and verify block and value checksums.

A deterministic test holds the block cache lock until an overwrite of the
same key completes. The stalled reader gets the old value and the next
reader gets the replacement. With server and packed SQL enabled, 50 focused
tests passed (direct admission, cache, inline values, compaction, rollover).
The library passed Clippy with warnings denied.

## macOS arm64

Release binaries, 500,000 keys, four readers and one writer, six adjacent
pairs in three ABBA cycles. The mixed workload checked 1,920,000 values
and 4,800 writes after reopening. An additional 720,000 reads ran in
single-reader controls including warmup, with matching cache counters.

| Median per process | A | B | Pairs with lower B |
|---|---:|---:|---:|
| Mixed elapsed s | 1.5434 | 1.5450 | 3/6 |
| PUT p99 µs | 5130.5 | 4310.8 | 4/6 |
| GET p99 µs | 31.0 | 28.4 | 6/6 |
| Wide GET/s | 168,013 | 168,075 | 2/6 |
| Hot GET/s | 2,183,786 | 2,152,975 | 5/6 |

Only a start barrier is shared on macOS. Some writes can run after the
readers finish. Linux synchronizes every group of five reads per reader
with one write. Neither setup includes TLS, ingress or SQL. Timings are
specific to these machines and schedules.

## Repeat

From this directory run `python3 -B ../2026-12-13-point-concurrency/analyze.py`
to check the two archived reports. To repeat from source follow the
[preceding instructions](../2026-12-13-point-concurrency/README.md)
using `580f9117` for the archive. Use the preceding mac.patch.gz, run.py,
linux.py and analyze.py. Replace point.patch.gz and linux.patch.gz in the
disposable lab with the files from this directory before building.
The Linux patch includes both paths in one binary. HOLD=1 selects A.

# KV scans under memory pressure and concurrent durable writes

## Economy scan on Atlas

One complete measurement per engine on x86-64 Linux, two CPUs, 64 MiB cgroup v2 limit,
no swap. The fixture has one million 16-byte permuted keys, each with a
64-byte value. Creation ran outside the memory limit. Each measured
process reopened its own fixture. Before each open the driver synced
and requested eviction of only that fixture's files. Opening includes
verification which can warm pages. Scan time and physical read counters
start after open. Peak RSS includes opening. Every cgroup reached its
64 MiB cap including filesystem cache, with no OOM event.

| Engine | Seconds | Keys/s | Disk read MiB | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: |
| Economy control | 250.3832 | 3,994 | 4,308.9 | 12.4 |
| Economy with Linux hints | 33.9266 | 29,475 | 3,345.7 | 12.2 |
| SQLite 3.49.1 | 8.5147 | 117,443 | 116.9 | 6.6 |

Both EMDA builds use the same benchmark and the default 32 KiB checkpoint
blocks. The control uses engine sources from `7b75c58a`. SQLite uses the
bundled library, WAL/FULL and WITHOUT ROWID. All three request ordered
pages of 1,024 key/value pairs, check strict order across page boundaries
and hash length-prefixed keys and values. SQLite previously selected
only keys. Historical scan timings omit this hash. The independent
Python model in [verify.py](verify.py) generates the expected hash
directly from the fixture definition.

The Linux path samples the first eight values on public recovered-view
scans of at least 64 entries. After at least six jumps over 64 KiB and
200 microseconds elapsed, it hints small scattered values with WILLNEED
and drains windows of up to 32 in key order. This requires a shared file
handle. Other paths retain the sequential reader. Checksums and page
limits still apply. This overlaps disk waits but leaves the values in log
order. SQLite reads about 29 times fewer physical bytes in this sample.
The scan measures embedded KV, outside Harbor and TLS.

## Normal KV on Raspberry Pi 5

Native NVMe ext4, CPUs 0 and 1. Each client writes 1,000 unique 8-byte
keys with 64-byte values and reads each value back immediately. Each
engine closes and verifies every pair again after reopen. The table uses
medians of three rounds with order reversed in round two. Throughput
counts completed write/read pairs per second. Write latency excludes
the read. Peak RSS covers the process through verification. The high
aggregate throughput reflects concurrent group commit. A typical
individual write still takes longer than on SQLite.

| Pair | Clients | Engine | Pairs/s | Write p50 / p95 / p99 µs | Peak RSS MiB |
| --- | ---: | --- | ---: | ---: | ---: |
| Default | 3 | Store | 2,597 | 1,107 / 1,323 / 1,519 | 3.38 |
| Default | 3 | SQLite | 1,343 | 472 / 1,189 / 1,313 | 5.06 |
| Default | 16 | Store | 13,188 | 1,180 / 1,298 / 2,296 | 6.41 |
| Default | 16 | SQLite | 1,553 | 466 / 1,159 / 1,371 | 10.14 |
| Preallocated | 3 | Store | 5,648 | 497 / 579 / 1,030 | 3.50 |
| Preallocated | 3 | SQLite | 1,361 | 453 / 1,183 / 1,287 | 5.08 |
| Preallocated | 16 | Store | 28,173 | 549 / 603 / 653 | 7.12 |
| Preallocated | 16 | SQLite | 1,551 | 459 / 1,123 / 1,402 | 9.62 |

The two Pi comparisons used the same baseline EMDA executable from
`7b75c58a`. SQLite 3.54.1 WAL/FULL used the pinned
[previous binary](../2026-12-02-kv-inline-medium-keys/README.md#raspberry-pi-5-confirmation-of-the-second-variant)
with a 15-second busy timeout. Linux preallocation is opt-in and waits
for both the log and marker syncs. See the [recovery limits](../2026-11-29-preallocated-kv-store/README.md).
The third 16-client preallocated round slowed to 18,997 pairs/s with
a 4,442 µs write p99. All rounds are included.

## Reproduction

Build the `economy_index_bench` release example with the current benchmark
source in both builds. Name the binaries `control` and `candidate`.
In a clean scratch directory on a Linux Docker host, place those binaries,
[matrix](matrix) and [pressure](pressure), then run `sh matrix "$PWD"`.
The harness uses a Debian bookworm slim container and binds the scratch
directory to /bench. See [scale.log](scale.log).

For Pi place the release `durable_kv_write_bench` executable as `baseline`
alongside the pinned `sqlite-store`. Run `python3 pi.py default` and
`python3 pi.py pi` in a clean scratch directory. Compress each JSONL
with gzip. The accompanying [driver](pi.py) consolidates the two original
invocations. Run `python3 verify.py` here to check the archived measurements.

## Rejected normal-profile experiment

A separate three-round Pi comparison tried skipping the prepared batch
updates vector for groups containing only point operations. Both sides
used preallocation. With three clients, median throughput moved from
6,009 to 6,099 pairs/s. With 16 clients it moved from 28,038 to 26,447
and median write p99 rose from 737 to 1,464 µs. The second candidate
round had a particularly long tail. These short runs cannot attribute
the slowdown to the allocation change. They did not establish a reliable
gain either, so the production write path stays unchanged.

For that comparison, build the same example after applying the archived
[experimental patch](point.patch.gz) to the benchmark baseline with the
Linux scan changes, name it `point`, then run `python3 pi.py point`.
The [raw output](point.log) records both executable hashes.

As a separate warm-cache check, [warm](warm) pre-reads the 240,000-key
fixture's log in a 128 MiB cgroup before each run. The [four passes](warm.log)
recorded zero physical scan reads. Control took 0.370 and 0.286 s,
candidate 0.296 and 0.327 s. The ranges overlap.

The initial remote control process exited without its final output
reaching the client. The archived 64 MiB control row comes from a repeat
on the same fixture, recorded on the host. The original partial line
identifying the variant is omitted. No timing was inferred for that run.

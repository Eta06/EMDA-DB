# Scattered checkpoint bulk reads on Linux

The experiment compared the existing sorted, coalesced log reader (A)
with bounded Linux WILLNEED hints (B) in one instrumented build of 55421012.
The product change limits this policy to CheckpointStore bulk reads.
Neither single-key GET nor the server protocol uses this optimization.

## Results

All 786,432 timed values matched their expected 64 bytes. The 32 reader
processes reported zero OOM events. With a 64 MiB cgroup the hint arm
delivered more keys per second in all 12 adjacent pairs. At 256 MiB
neither arm read from disk in the continuing pass and each won two pairs.
Open plus both passes took 2.08% longer at that higher limit.

Each cell gives medians over four processes, A → B. Rates include key
generation and verification. Batch latency measures only get_many.
The last column sums open and both passes per process before aggregation.
Other columns describe the continuing pass.

| Limit MiB | Keys/call | Keys/s | Batch p99 ms | CPU ticks | Read MiB | Total s |
|---:|---:|---:|---:|---:|---:|---:|
| 64 | 16 | 2,730 → 6,028 | 13.50 → 8.98 | 67 → 54.5 | 44.05 → 39.49 | 9.800 → 5.162 |
| 64 | 64 | 6,736 → 16,736 | 15.47 → 7.30 | 59.5 → 44 | 44.20 → 38.28 | 4.047 → 1.869 |
| 64 | 256 | 2,474 → 13,885 | 210.64 → 27.38 | 69.5 → 44.5 | 45.29 → 38.07 | 10.640 → 2.577 |
| 256 | 64 | 30,086 → 30,657 | 12.22 → 12.23 | 40 → 40 | 0 → 0 | 1.325 → 1.352 |

## Method and limits

Atlas Linux x86-64, shared host, two CPUs per container, no swap.
The [setup log](trial.log) records preparation and reclaim at 768 MiB.
One million 16-byte keys with ordinal-specific values used the default
log-backed layout, an 8 MiB block cache and no intervening updates.
Each process started after eviction of fixture pages only. The driver
checked large-file residency before launch. Each pass drew 12,288 keys
with replacement, continuing the seeded sequence in the second pass.
Two ABBA cycles per size ran sequentially. The host load varied, so compare
within a row. A 256-key pass has only 48 samples and its nearest-rank p99
is the maximum. These trials cannot establish tail behavior under sustained
mixed traffic, concurrent writer delay or relative performance against SQLite.

B considers at least 16 small nonempty log locations when the first four
sorted offsets span over 64 KiB. After processing at least four locations
it stops considering hints if less than 100 microseconds have elapsed.
Otherwise it advises up to 24 upcoming locations at a time for values up
to 4 KiB. The kernel can ignore hints. Each value still goes through the
existing synchronous read and checksum path. The probe uses a process
switch for A/B. Production uses a compile-time choice at the call site.

## Reproduction

Use the pinned Docker images from the earlier studies, 4 KiB pages,
and private disposable scratch on Linux. Build dependencies require
network access. The measured containers have networking disabled.
From the repository root run

```bash
set -eu
r=benchmarks/results/2026-12-13-bulk-read
lab=$(mktemp -d /var/tmp/emda-bulk.XXXXXXXX)
git archive 55421012 Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$lab"
cp benchmarks/results/2026-12-13-page-groups/{pages.py,vacuum.c} "$lab/"
cp benchmarks/results/2026-12-13-unique-stream/build.sh "$lab/"
cp "$r"/{analyze.py,run.py,trial.sh,probe.patch.gz} "$lab/"
cd "$lab"
gzip -dc probe.patch.gz | git apply -
sh build.sh
sh trial.sh
python3 -B analyze.py "$(sha256sum economy_index_bench | cut -d' ' -f1)" *.jsonl
```

For the archived reports run in this directory

```bash
grep 'jsonl$' trial.log | sha256sum -c -
python3 -B analyze.py 7d9440f8a22ede945aabebe0a31e231d8b948cff383ee49c1ca518fa79bca473 *.jsonl
```

# Continuing random reads after maintenance with distinct values

Source 703b94dd. The example-only patch embeds the ordinal in the first
eight bytes of each 64-byte value. This distinguishes even keys separated
by multiples of 251. The remaining 56 bytes use the earlier repeating
pattern. An independent Python model sorts the million 16-byte keys by
their permuted high word and hashes the length-prefixed key/value stream.
The expected SHA-256 is
`ac6ad3299f2588eeed06ebed0f023bc2bae2b4721ffc28dae6bb825b6f97ccde`.

## Results

All 18 million scanned rows and 2.16 million point reads passed.
No OOM occurred. All 36 reader cgroups reached the 64 MiB limit including
file cache. Peak cgroup memory therefore cannot rank the engines.
Medians below are over six processes per column per workload. Scan time
excludes open. RSS and anonymous memory are sampled after the second
pass. Rate, latency, CPU ticks and requests per GET cover that pass.

| Metric | A, log | P, inline point | E, compact SQLite |
|---|---:|---:|---:|
| Selected index plus log or SQLite file, MB | 135.00 | 199.00 | 89.14 |
| Scan seconds | 0.6044 | 0.5963 | 0.5819 |
| Open seconds | 0.7994 | 1.3104 | 0.0013 |
| Open read MiB | 161.20 | 283.29 | 0.016 |
| GET/s | 3,288 | 6,486 | 8,324 |
| p50 µs | 283.0 | 8.8 | 12.7 |
| p99 µs | 1,184 | 758 | 674 |
| CPU ticks | 365 | 115 | 142 |
| Requests/GET | 0.806 | 0.367 | 0.510 |
| Continuing read MiB | 216.00 | 86.72 | 173.48 |
| RSS KiB | 12,940 | 6,922 | 7,166 |
| Anonymous KiB | 9,324 | 3,414 | 2,824 |
| Open and both passes, seconds | 37.48 | 19.27 | 17.05 |
| Open and both passes, read MiB | 595.79 | 456.87 | 358.30 |

E beat P and P beat A on continuing throughput and total elapsed time
in all six rounds. P read 50% fewer bytes than E on the continuing pass
but 27.5% more including startup and both passes. Its median rate was
22.1% below E. The median RSS advantage of 244 KiB coincided with
590 KiB more anonymous memory. The disk sizes omit auxiliary files
and preparation checkpoints. The shared host varied substantially.
P ranged from 5,545 to 8,613 GET/s and E from 6,910 to 9,087 GET/s.
Keep the point policy opt-in. Further work on open must include
subsequent page-cache misses, as the [earlier reserve study](../2026-12-13-reserve-open)
shows.

## Method

Atlas Linux x86-64, ext4, 4 KiB pages, one embedded client per process.
Each reader had two CPUs, 64 MiB and no swap. Before each run the driver
requested eviction of that fixture only and checked zero resident pages
for files of at least 1 MiB using mincore. Opening an EMDA store verifies
its checkpoint and log prefix and can repopulate those pages.

All arms insert the same records in batches of 1,000 and compact before
reading. Preparation and maintenance run separately with 768 MiB. The
two EMDA preparations use the example's in-memory store to seed a managed
checkpoint. This is outside the reader budget. No write or maintenance
throughput comparison is intended.

- A uses economy after reclaim with log-backed values, the default 32 KiB
  block target and an 8 MiB verified-block cache.
- P uses economy after inline reclaim, with page groups, no retained block
  cache and optional Linux random advice for checkpoint point reads.
- E uses SQLite WITHOUT ROWID with a cached statement, WAL and FULL
  synchronization. VACUUM INTO uses the benchmark's bundled SQLite
  library. The compacted copy passes integrity_check before timing.

Six rounds per workload use all permutations. Each scan checks strict
ordering across pages of 1,024 entries. Each fresh point reader checks
60,000 warmup draws and 60,000 further draws with replacement, continuing
the seeded sequence. Total seconds sum open and both timed passes for
each process before taking medians. Read bytes come from process I/O
counters. Guest device requests use cgroup io.stat on 254:0 and may
include merged reads and read-ahead. A and P change several policies
together. This comparison cannot attribute changes to radix routing,
isolate a single policy or predict TLS or mixed-write performance.

## Reproduction

From the repository root, use a fresh private directory on Linux with
the pinned images cached and Docker creating files owned by the caller.
The script uses the page residency driver and vacuum helper from the
[page grouping study](../2026-12-13-page-groups).

```sh
set -eu
lab=$(mktemp -d)
r=benchmarks/results/2026-12-13-unique-stream
git archive 703b94dd Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$lab"
cp "$r"/*.py "$r"/*.patch "$r"/build.sh "$lab/"
cp benchmarks/results/2026-12-13-page-groups/pages.py benchmarks/results/2026-12-13-page-groups/vacuum.c "$lab/"
cd "$lab"
git apply --unidiff-zero unique.patch scan.patch
sh build.sh
python3 -B run.py > linux.jsonl 2> setup.log
python3 -B analyze.py linux.jsonl "$(sha256sum economy_index_bench | cut -d' ' -f1)"
```

Check the archived series from this directory using the measured binary's
SHA-256. The analyzer expects the recorded guest device number.

```sh
python3 -B analyze.py linux.jsonl e7fb94354df1ca0b8d84efb7050f5b1175f4bccf6eaa0161a022c0b265ae72cd
```

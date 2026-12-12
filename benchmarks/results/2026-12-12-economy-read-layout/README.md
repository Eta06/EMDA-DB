# Read layout and process memory at one million keys

We ran one embedded reader at a time on Atlas Linux x86-64. All read
processes ran the same benchmark with two CPUs, 64 MiB total memory
and no swap. No TLS, SDK, concurrent writers, or remote services are in
the timing. Open is timed separately. EMDA verifies a log prefix and
checkpoint during open, while SQLite defers most work. A short-lived
process may spend more time opening EMDA than serving requests.

Each store contains the same million permuted 16-byte keys and 64-byte
values. [Preparation](prepare.log) ran under a separate 768 MiB limit
and used the ordinary engine to create the initial checkpoint. The
economy read trials then used a managed base with no delta runs.
For the inline fixture we also ran reclaim under that larger limit.
Reclaim sorted the log and produced an index containing the values.
The inline store therefore has a different physical layout and more
storage overhead. The comparison cannot isolate inlining alone.

The SQLite database file was 99,119,104 bytes. The ordinary layout of
the economy fixture used a 101,026,028-byte log and a 34,000,100-byte
selected checkpoint. The inline store had a 101,000,028-byte log and
a 98,000,100-byte checkpoint, around twice the SQLite file size.
These sizes exclude locks, metadata and extra setup checkpoints
outside the selected generation.

Before starting each process, the driver requested page eviction on
only that fixture's files. Open can repopulate them. A first pass reads
20,000 pseudorandom keys with replacement and a repeat replays the same
sequence. Every result is checked. Rates include comparison. Latencies
measure individual lookups. Physical reads are process I/O counter
deltas within each pass. RSS and anonymous memory come from smaps_rollup
at pass end, not peaks. The JSON includes separate process and cgroup
peaks. File memory sampled after exit cannot be added to those peaks.

## Layout comparison

A uses SQLite WAL FULL with a WITHOUT ROWID table. B uses default
economy with an 8 MiB verified block cache. C and D read the same
reclaimed inline store with a 1 MiB cache. C uses 32 KiB blocks and D
uses a 4 KiB experimental reader setting. Four balanced rounds at
`df17504b`. Each table gives the median of the individual run statistics.

| Arm | Open s | Pass | GET/s | p50 µs | p99 µs | Read MiB | RSS MiB | Anon MiB |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| A | 0.001 | first | 4,118 | 245.4 | 1207.8 | 67.9 | 6.53 | 2.44 |
| A | 0.001 | repeat | 4,322 | 108.8 | 1149.6 | 85.1 | 6.61 | 2.46 |
| B | 0.778 | first | 2,817 | 318.3 | 1482.3 | 73.5 | 12.36 | 8.86 |
| B | 0.778 | repeat | 3,072 | 301.4 | 1331.9 | 71.2 | 12.39 | 8.89 |
| C | 1.443 | first | 2,724 | 47.9 | 2624.0 | 373.7 | 5.47 | 1.95 |
| C | 1.443 | repeat | 3,469 | 46.9 | 1127.7 | 345.5 | 5.47 | 1.95 |
| D | 1.305 | first | 4,352 | 15.1 | 1283.3 | 87.2 | 7.06 | 3.57 |
| D | 1.305 | repeat | 4,906 | 15.2 | 1035.7 | 98.7 | 7.06 | 3.57 |

## No retained verified blocks

The next series disables the application block cache on the inline store.
A remains SQLite. B, C and D use 8, 16 and 4 KiB blocks respectively.
The driver still verifies every block on a miss. File pages can stay
resident subject to the 64 MiB limit. This repeats four balanced rounds.
Compare within a table. SQLite itself ran at different speeds between
series on this shared machine.

| Arm | Open s | Pass | GET/s | p50 µs | p99 µs | Read MiB | RSS MiB | Anon MiB |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| A | 0.002 | first | 4,450 | 257.4 | 906.3 | 67.9 | 6.53 | 2.44 |
| A | 0.002 | repeat | 5,407 | 105.8 | 798.0 | 85.0 | 6.64 | 2.45 |
| B | 1.443 | first | 4,356 | 18.0 | 885.2 | 122.9 | 5.13 | 1.62 |
| B | 1.443 | repeat | 4,558 | 16.9 | 939.9 | 126.1 | 5.13 | 1.62 |
| C | 1.417 | first | 3,730 | 25.6 | 1259.8 | 213.1 | 4.61 | 1.16 |
| C | 1.417 | repeat | 4,129 | 24.4 | 993.6 | 206.2 | 4.61 | 1.16 |
| D | 1.295 | first | 4,980 | 12.5 | 882.0 | 83.6 | 6.03 | 2.53 |
| D | 1.295 | repeat | 5,543 | 12.2 | 858.1 | 94.5 | 6.03 | 2.53 |

In this series the 4 KiB reader used less RSS than SQLite on repeat,
but slightly more anonymous memory, with a worse median p99. Smaller
blocks increased directory size. Larger blocks reduced directory size
but required more disk traffic per lookup.

## In-memory directory comparison

A uses SQLite. B and C read the same inline store with 4 KiB blocks and
no verified block retention. B uses the original executable. C changes
only the EMDA directory representation at `ae64917c`, keeping block
lengths as checked 16-bit integers. A block is at most 32 KiB. Block
offsets remain 64-bit. The six rounds cover every ordering once.


| Arm | Open s | Pass | GET/s | p50 µs | p99 µs | Read MiB | RSS MiB | Anon MiB |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| A | 0.001 | first | 4,220 | 259.0 | 995.9 | 67.9 | 6.55 | 2.44 |
| A | 0.001 | repeat | 4,991 | 107.9 | 1059.7 | 84.8 | 6.64 | 2.46 |
| B | 1.372 | first | 4,560 | 13.2 | 1023.7 | 83.7 | 6.01 | 2.52 |
| B | 1.372 | repeat | 5,808 | 12.0 | 796.2 | 86.2 | 6.04 | 2.52 |
| C | 1.393 | first | 5,032 | 12.4 | 893.2 | 83.1 | 5.83 | 2.43 |
| C | 1.393 | repeat | 5,147 | 12.1 | 1088.2 | 97.6 | 5.85 | 2.43 |

The smaller directory saves 256 KiB of allocated block descriptors
at a capacity of 32,768. C used 0.19 MiB less RSS on repeat than B.
Pass rates moved in opposite directions. Six rounds do not establish
a speed improvement from the smaller directory.

## Including startup

Each entry is the median of per-process totals calculated by
`totals.py`. Arm letters refer to the corresponding series above.
The first two timing columns include opening the database. Total read
includes opening and both passes, measured at the storage layer.

| Series | Arm | Open + 20k s | Open + 40k s | Open MiB | Total read MiB |
|---|---|---:|---:|---:|---:|
| initial | A | 4.859 | 9.499 | 0.016 | 153.0 |
| initial | B | 8.001 | 14.504 | 161.227 | 306.0 |
| initial | C | 8.833 | 14.642 | 283.289 | 1002.5 |
| initial | D | 5.900 | 9.944 | 283.289 | 469.7 |
| zero | A | 4.500 | 8.198 | 0.016 | 153.0 |
| zero | B | 6.000 | 10.391 | 283.289 | 532.2 |
| zero | C | 6.730 | 11.524 | 283.289 | 702.7 |
| zero | D | 5.406 | 8.908 | 283.289 | 461.4 |
| packed | A | 4.741 | 8.665 | 0.016 | 152.8 |
| packed | B | 5.730 | 9.013 | 283.289 | 453.2 |
| packed | C | 5.398 | 9.335 | 283.289 | 464.4 |

All 50 runs reached the 64 MiB cgroup limit. None reported OOM.
The two passes verified 2,000,000 results across the runs. The packed
C configuration had 3.1% higher median repeat throughput than SQLite
and used less process memory. Its median repeat p99 was higher and
opening plus 40,000 reads took 7.7% longer. Total physical reads were
about three times higher. This matters for short-lived workers.
These experimental settings do not change server defaults.
## Reproduce

Use a new private Linux x86-64 directory on a disposable filesystem.
The run uses Docker, cgroup v2, a native Python 3 interpreter and
Linux per-file cache eviction advice. Run from a clone containing both
revisions. The build and runtime images are pinned. Put the two images
in the Docker image cache before starting.

```bash
set -euo pipefail
out="$PWD/benchmarks/results/2026-12-12-economy-read-layout"
work=$(mktemp -d)
git archive df17504b Cargo.toml Cargo.lock examples src | tar xf - -C "$work"
git show ae64917c:src/checkpoint_view.rs > "$work/new.rs"
cp "$out/lab.py" "$out/zero/zero.py" "$out/packed/compare.py" "$work/"
cd "$work"
build() {
  docker run --rm --pull=never --cpus=2 --memory=3g --memory-swap=3g \
    -v "$work:/lab" -w /lab -e CARGO_INCREMENTAL=0 \
    rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 \
    cargo build --release --locked -j2 --example economy_index_bench
  cp target/release/examples/economy_index_bench "$1"
}
build economy_index_bench
mkdir zero packed
python3 lab.py > raw.jsonl
python3 zero.py > zero/raw.jsonl
cp new.rs src/checkpoint_view.rs
build compact
python3 compare.py > packed/raw.jsonl
for dir in . zero packed; do
  cp "$out/$dir/report.py" "$dir/"
  python3 "$dir/report.py"
done
cp "$out/totals.py" .
python3 totals.py
```

The scripts retain the three fixture directories for successive runs.
Remove the private workspace after preserving results. The experiment
changes no global kernel settings or production defaults.

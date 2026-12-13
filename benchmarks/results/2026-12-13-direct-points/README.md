# Preserving the checkpoint working set at startup

Linux x86-64, Atlas, ext4, two CPUs, no swap. Baseline 8706cbff uses
the [distinct-value workload](../2026-12-13-unique-stream) and the
same release example binary (SHA-256
`e7fb94354df1ca0b8d84efb7050f5b1175f4bccf6eaa0161a022c0b265ae72cd`).
The reader is economy-point with a reclaimed inline base and no delta
runs. Each trial reopens the same million-key store. We tested two
changes separately against the buffered baseline B.

## D, experimental direct verification

D requests the existing Linux EMDA_PROBE_VERIFY_DIRECT=1 probe.
A supporting filesystem can provide an O_DIRECT reader for the aligned
log prefix. The tail still uses the ordinary log descriptor. The engine
checks the log digest and reuses verified live totals without warming
the checkpoint a second time if direct reads were used. The I/O counters
are consistent with that path on this host. We did not trace syscalls.

| Median | B 64 MiB | D 64 MiB | B 384 MiB primed | D 384 MiB primed |
|---|---:|---:|---:|---:|
| Open ms | 1329 | 688 | 634 | 539 |
| Open read MiB | 283.29 | 189.83 | 0.008 | 96.33 |
| Open and 120k GETs, s | 23.227 | 21.252 | 1.403 | 1.362 |
| Open and 120k GETs, read MiB | 456.40 | 361.95 | 0.008 | 96.33 |
| Continuing GET/s | 5,890 | 6,141 | 154,731 | 146,971 |
| Continuing p99 µs | 784 | 931 | 9.31 | 10.21 |

D reduced elapsed time including open in all pairs. With a 64 MiB
limit the median reduction was 8.5%, with 20.7% fewer read bytes.
Continuing p99 was higher at the median and lower in three of six
pairs. With the files primed, D incurred about 96 MiB of extra
physical reads per open and had higher continuing p99 in every pair.
Do not enable direct verification by default on the basis of this test.

## N, buffered block verification

N keeps the buffered read order and checks every base block against the
SHA-256 digest derived at authenticated open. With no delta runs, the
reserve reuses the live totals computed from those same bytes, then
includes overlay puts. Previously the reserve decoded every record again.
With delta runs the existing merged walk is still required. File formats,
per-block read charges and the checks at authenticated open are unchanged.

| Median | B 64 MiB | N 64 MiB | B 384 MiB primed | N 384 MiB primed |
|---|---:|---:|---:|---:|
| Open ms | 1421 | 1377 | 625 | 584 |
| Open read MiB | 283.29 | 283.29 | 0.008 | 0.008 |
| Open and 120k GETs, s | 16.893 | 15.978 | 1.363 | 1.316 |
| Open and 120k GETs, read MiB | 456.68 | 456.86 | 0.008 | 0.008 |
| Continuing GET/s | 7,908 | 7,928 | 162,731 | 168,002 |
| Continuing p99 µs | 697 | 619 | 9.32 | 8.97 |

N opened faster in five of six pairs at 64 MiB and three of four primed
pairs. The median reductions were 3.1% and 6.6% respectively. Total
elapsed time improved in only three of six pairs at 64 MiB. The change
targets duplicate decode work. It does not solve the cold read volume
or establish a sustained throughput gain. Both series together verified
4.8 million point results and eight million scanned rows without OOM.
The N release example SHA-256 was
`9d2b285512da0fdc480835393244f9ef39e1d3d2a2fca51f640cfe1ffce9fb19`.

## Method

Each series starts with four full scans checked against the independent
model, then four pairs at 384 MiB and six pairs at 64 MiB. Each fresh
container starts after file-specific eviction and mincore checks of large
files. At 384 MiB a shell first reads the complete log and selected index
inside the same container before launching the reader. The priming I/O
and time are excluded from process counters. At 64 MiB there is no
priming. The 768 MiB preparation budget is separate.

Each reader checks 60,000 warmup draws followed by 60,000 more draws
with replacement. Total time sums open and both passes per process before
taking the median. Trial order is balanced within each pair of arms.
Compare B to its own paired treatment only. Shared-host noise affects
these small samples. The experiment covers embedded reads on one
filesystem. It excludes live service wake, concurrent writes, other
value sizes and storage devices.

## Reproduction

Run from the candidate checkout on Linux with the same image, device
and file ownership prerequisites as the distinct-value benchmark.
Use a fresh private scratch directory. The second build reuses Cargo
dependencies and refreshes the changed source timestamps.

```sh
set -eu
r="$PWD/benchmarks/results/2026-12-13-direct-points"
u="$PWD/benchmarks/results/2026-12-13-unique-stream"
src="$PWD"
lab=$(mktemp -d)
git archive 8706cbff Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$lab"
cp "$r"/run.py "$r"/paired.py "$r"/*.sh "$u"/model.py benchmarks/results/2026-12-13-page-groups/pages.py "$lab/"
cd "$lab"
git apply --unidiff-zero "$u/unique.patch" "$u/scan.patch"
git apply --unidiff-zero "$r/driver.patch"
sh build.sh
python3 -B run.py > linux.jsonl 2> setup.log
cp "$src/src/checkpoint_view.rs" src/
cp "$src/src/checkpoint_store/delta_quota.rs" src/checkpoint_store/
touch src/checkpoint_view.rs src/checkpoint_store/delta_quota.rs
sh candidate.sh
python3 -B paired.py > paired.jsonl
base=$(sha256sum economy_index_bench | cut -d' ' -f1)
new=$(sha256sum candidate | cut -d' ' -f1)
python3 -B "$r/analyze.py" linux.jsonl "$base"
python3 -B "$r/analyze.py" paired.jsonl "$base" "$new"
```

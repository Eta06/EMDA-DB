# Reserve initialization on a verified base

This experiment compares `931e78f8` with `0eaa94de` on the same
one-million-key data per configuration. The baseline walks all checkpoint
blocks again after verification to compute the reclaim reserve. The
candidate accumulates the same counters during verification. When any
published delta runs exist the candidate still merges indexes. Both
builds authenticate the checkpoint and hash the log prefix.

A and B use the default economy layout. C and D use the experimental
inline layout after reclaim, 4 KiB blocks and zero verified-block cache.
A and C use the baseline. B and D use the candidate. The baseline
prepares both stores. Each fresh process has two CPUs, a 64 MiB
cgroup limit and no swap. Preparation has a separate 768 MiB limit.
The [original driver](../2026-12-12-economy-read-layout/lab.py)
requests eviction of fixture file pages before each read process.
Each process verifies 20,000 pseudorandom point reads and repeats them.
Physical reads are process storage counters. Times exclude container
startup and process teardown.

## Results

Medians of two runs per arm, ordered ABCD then DCBA on Atlas Linux x86_64.
The total columns include open and both passes.

| Arm | Open s | Open read MiB | Open + 40k s | Total read MiB | Repeat RSS MiB |
|---|---:|---:|---:|---:|---:|
| A | 0.638 | 161.23 | 17.479 | 305.96 | 12.38 |
| B | 0.582 | 128.80 | 18.422 | 305.58 | 12.37 |
| C | 1.355 | 283.29 | 10.125 | 462.97 | 5.94 |
| D | 1.025 | 189.83 | 12.069 | 415.38 | 6.00 |

On the default layout opening read 32.43 MiB less. Almost all of
that saving moved to the first lookup pass. The two first passes
read 73.8 and 73.5 MiB on A, 105.2 and 105.3 MiB on B. Opening plus
40,000 lookups was 5.4% slower on B. Inline opening read 93.46 MiB
less. D took 19.2% longer including lookups. Removing the second
index pass also removes its page warming effect.

## Follow-up with direct log verification requested

The same two binaries ran again in the same order. Only B and D
requested the existing Linux `EMDA_PROBE_VERIFY_DIRECT=1` option.
The probe can fall back to buffered reads on unsupported filesystems.
The comparison combines reserve reuse and the probe. It cannot
separate their effects or establish whether the kernel bypassed its
cache on every read.

| Arm | Open s | Open read MiB | Open + 40k s | Total read MiB | Repeat RSS MiB |
|---|---:|---:|---:|---:|---:|
| A | 0.711 | 161.23 | 15.336 | 303.97 | 12.38 |
| B | 0.504 | 128.80 | 15.458 | 270.72 | 12.30 |
| C | 1.610 | 283.29 | 9.494 | 450.51 | 6.02 |
| D | 0.824 | 189.83 | 9.132 | 380.52 | 5.90 |

With the probe requested, B used 10.9% fewer physical bytes overall
and D used 15.5% fewer. Open plus lookups took 0.8% longer on B and
3.8% less time on D. This is too small a sample for a general speed
claim. Direct verification remains opt-in. The follow-up implementation
at `8cb6d9d5` keeps the original index pass for buffered verification
and fallback. It reuses the verified totals only if at least one
aligned part of the prefix used direct reads and no runs overlap.

The first attempted comparison was discarded before collecting a
paired result. Preserved source timestamps caused Cargo to reuse the
baseline executable. The repeated run forced recompilation. Both
reports check the two binary hashes and the recorded run order.

## Final path check

One additional pass per arm on a single build at `8cb6d9d5` verified
160,000 values in total, with no OOM. In [these records](gated.jsonl),
A and C use buffered verification. B and D request direct verification.
For the default layout, opening read 161.23 MiB buffered and 128.80 MiB
with the probe. For inline it read 283.29 and 189.83 MiB respectively.
This checks the path selection on this host only.

## Reproduction

Start at the repository root with the pinned build and runtime
images cached locally. Use a private workspace on Linux with cgroup v2.
Each revision builds in a separate target directory. Compare the
binary hashes before running. Keep the raw results and remove the
private workspace afterwards.

```bash
set -euo pipefail
results="$PWD/benchmarks/results"
work=$(mktemp -d)
cp "$results/2026-12-12-economy-read-layout/lab.py" "$work/"
cp "$results/2026-12-13-reserve-open/"{open,open-report,direct,direct_lab,gated}.py "$work/"
build() {
  mkdir "$work/$1-src"
  git archive "$2" Cargo.toml Cargo.lock examples src | tar xf - -C "$work/$1-src"
  docker run --rm --pull=never --cpus=2 --memory=3g --memory-swap=3g \
    -v "$work/$1-src:/lab" -w /lab -e CARGO_INCREMENTAL=0 \
    rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 \
    cargo build --release --locked -j2 --example economy_index_bench
  cp "$work/$1-src/target/release/examples/economy_index_bench" "$work/$1"
}
build baseline 931e78f8
build candidate 0eaa94de
build final 8cb6d9d5
cd "$work"
sha256sum baseline candidate final
if cmp -s baseline candidate; then exit 1; fi
python3 open.py > open.jsonl 2> prepare.log
python3 open-report.py
python3 direct.py > direct.jsonl
python3 open-report.py direct.jsonl
python3 gated.py > gated.jsonl
```

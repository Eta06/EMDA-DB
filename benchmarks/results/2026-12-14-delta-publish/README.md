# Economy delta publication under atomic writes

Two separate Linux x86-64 ext4 comparisons against cc221ad6. Each
comparison uses its own baseline trials. The server and Python client
share two CPUs and the indicated memory cap. These are unsigned builds.

## Method

Each arm starts a fresh project and server. One persistent hybrid TLS
session writes a warmup key and then 1,024 batches of 16 distinct keys.
The driver checks for zero delta runs immediately before and one after
the expected publication. It reopens the store after a clean restart and
compares every one of the 16,384 values. The [earlier trace](../2026-12-14-atomic-sync/)
explains why the 4 KiB workload publishes on request 1,017. At 64 bytes,
the key limit triggers publication on request 1,024.

The 512 MiB series uses eight pairs (AB BA BA AB twice) and distinct
4 KiB payloads. The 64 MiB series uses four pairs in reverse order and
reuses 256 payloads to bound client memory. Compare within a series.
The two 64-byte controls use 512 MiB, four pairs each, with keys in
increasing order or shuffled once with seed 42.

Numbers are medians across processes. Publication time includes the
whole triggering TLS request. Server CPU uses the server process clock.
Throughput includes the file checks outside the request timers. Peak
RSS is server VmHWM at the end of the write loop. One publication per
process is too rare to characterize with p99 alone.

## Parallel digest experiment

A scoped worker computes SHA-256 while the reader checks records.
The extra buffer, stack and synchronization cost matter under pressure.

| Shared cap | Publication ms A → B | Publication CPU ms A → B | Loop CPU change | Keys/s change | Request p99 change |
|---|---:|---:|---:|---:|---:|
| 512 MiB | 118.30 → 83.09 | 109.89 → 118.24 | +2.1% | −1.7% | +0.2% |
| 64 MiB | 156.89 → 154.36 | 145.32 → 170.24 | +8.7% | −8.9% | +10.4% |

Keep this prototype out of the engine. All eight 512 MiB pairs improved
the publication wait, but the 64 MiB series lost throughput and increased
tail latency. The server peak RSS medians were 11.45 → 11.61 MiB and
11.52 → 11.51 MiB respectively. No OOM was recorded in the pressure run.

## Adjacent key experiment

Try the next sorted overlay slot first, compare the entire key and
fall back to the original binary search on any mismatch. This changes
one lookup per replayed record during publication only.

| Value | Cap | Order | Publication ms A → B | Publication CPU ms A → B | Keys/s change | Request p99 change |
|---|---:|---|---:|---:|---:|---:|
| 4 KiB | 512 MiB | sequential | 107.17 → 106.97 | 100.27 → 99.81 | +6.0% | −5.3% |
| 4 KiB | 64 MiB | sequential | 162.19 → 155.18 | 145.10 → 142.82 | −9.5% | +17.3% |
| 64 B | 512 MiB | sequential | 26.99 → 16.63 | 19.61 → 11.85 | +10.2% | −11.2% |
| 64 B | 512 MiB | shuffled | 30.49 → 26.91 | 24.90 → 21.72 | +6.9% | +5.8% |

Retain the adjacent-key check for small ordered inserts. It adds no
heap allocation or worker. The triggering request used less CPU in
three of four ordered and four of four shuffled small-value pairs.
The shuffled workload usually falls back to binary search, so the size
of that difference warrants caution. There is no convincing improvement
for large values. In the pressure run only one of four pairs used less
publication CPU, and peak server RSS was 11.50 → 11.35 MiB.

Whole-loop changes cannot be attributed to this one request. Even
excluding that request, median server CPU moved −8.3% at 512 MiB and
+6.1% at 64 MiB for 4 KiB values. Repeat the memory-pressure and tail
checks on a controlled host before making a throughput claim. These
runs cover a clean restart, one client, and inserts into an empty
project. They do not establish concurrent write, crash or power-loss
behavior. The archived small-value driver corrects the progress display
to print request 1,024. The JSON recorded every request in both cases.

## Reproduction

From the repository root, verify the compressed samples, order, value
counts, SDK and binary hashes, and recompute the tables with Python 3.10+.

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-delta-publish"
for arm in parallel ordered; do
  (cd "$e/$arm"
   sha256sum -c archive.sha256
   if [ "$arm" = ordered ]; then sha256sum -c small.sha256; fi
   python3 ../review.py)
done
```

For fresh measurements, use Linux with Docker, pinned images from
build.sh and run.sh already cached, a disk-backed scratch directory,
and registry access for the initial locked Cargo build. Each trial uses
disposable loopback credentials. Keep the output directories for review.

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-delta-publish"
for arm in parallel ordered; do
  work=$(mktemp -d /var/tmp/emda-delta.XXXXXXXX)
  echo "$work"
  git archive cc221ad6 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python scripts deploy/harbor | tar xf - -C "$work"
  cp "$e/"*.sh "$e/"*.py "$e/$arm/source.sha256" "$work/"
  (cd "$work"
   sh build.sh
   cp target/release/emda-server baseline
   gzip -dc "$e/$arm/"*.patch.gz | git apply -
   sh candidate.sh
   if [ "$arm" = ordered ]; then sh small.sh; fi
   python3 review.py)
done
```

The comparison rejects identical binaries. A stale build and an
unbalanced pressure pilot were excluded before collecting these series.

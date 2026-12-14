# Economy foreground writes during verified delta replay

The maximum observed batch delay fell in all 24 matched pairs on Linux.
The reduction persisted through three publications and a merge. Keep
this as a prototype. The paired p99 changes were positive in all four
workloads, peak server RSS increased on every insert trial and the
background path left more work for recovery.

| Workload | Batches | Max ms A → B | p99.9 ms A → B | p99 ms A → B | Keys/s A → B | Server peak MiB A → B |
|---|---:|---:|---:|---:|---:|---:|
| Insert | 1,024 | 146.11 → 21.04 | 6.60 → 5.56 | 4.00 → 3.51 | 7,567 → 8,276 | 11.60 → 12.79 |
| Overwrite | 1,024 | 139.92 → 13.42 | 5.95 → 6.84 | 3.38 → 3.60 | 7,455 → 7,871 | 9.57 → 9.70 |
| Insert | 3,200 | 187.50 → 23.37 | 15.65 → 8.85 | 4.89 → 5.18 | 5,661 → 6,151 | 12.13 → 12.96 |
| Overwrite | 3,200 | 153.85 → 16.46 | 11.65 → 8.14 | 4.80 → 4.80 | 5,968 → 6,341 | 9.64 → 9.90 |

A is synchronous and B overlaps replay with appends. Each column shows
independent medians across processes. The median of within-pair percentage
changes can differ in sign. In table order paired p99 changed by +3.90%,
+4.41%, +5.91% and +2.81%. Nearest-rank p99.9 here is only the second or
fourth slowest call. Throughput improved in 6/8, 5/8, 3/4 and 3/4 pairs.
The sample is small and each process stops with a different tail size.

All 48 clean restarts verified 677,888 final values plus 48 warmup keys.
Every trial hit the memory cap and none reported OOM. All 40 background
publications caught up with 2.52–3.84 MiB of intervening writes. In the
longer trials the merged run covered 191.97 MiB for A and 176.73–178.18
MiB for B. Include restart and equal-boundary recovery cost in follow-up
work. Do not extrapolate these single-client results to multiple writers.

Before integration, bound extra map bytes before allocation, include
workspace in quota and worker admission, account for early publication
under tight disk limits and test competing foreground rollover, worker
shutdown, crashes and fault injection during the overlap. The probe only
requests work on the tested path. It lacks production error reporting and
backoff. A startup worker can also see a large pre-existing tail.

## Prototype

One disposable build of e9ac6f02. A retains synchronous publication at
the existing hard limit. In B, crossing 56 MiB in the batch path requests
the existing maintenance worker. The worker captures a committed end,
log identity, generation, selection and prefix digest under the writer
gate. It releases the gate and replays to that end into a separate
key-count-bounded map. Concurrent writes still go through ordinary
admission, synchronization and acknowledgement.

The worker then reacquires the gate, discards stale input, runs the usual
publication admission checks and extends the map and SHA-256 through
any intervening appends. It requires equality with the entire current
overlay, including tombstones, before staging. The writer gate still
covers that final walk, staging and manifest replacement. The foreground
hard-limit path remains available. A late worker can duplicate replay
work. Data changed externally after its bytes were read is outside this
check, as in synchronous replay. Reopening verifies the full prefix.

The diagnostic line records early and late bytes or a stale result. It
does not measure the exact time the gate was held. In particular, an
earlier publication moves some work into the next run. Each server
starts fresh. The screen cannot establish steady-state cost across folds.

## Workload

As in the [interval comparison](../2026-12-14-publication-cadence/), one
persistent hybrid TLS Python client issues 1,024 batches of 16 writes of
4 KiB each after one warmup key. The client and server share two pinned
CPUs and 64 MiB without swap on Atlas Linux x86-64. Insert trials use
16,384 distinct keys. Overwrite trials visit 256 keys 64 times with a
changed value each pass. Each workload uses eight matched pairs in order
AB BA BA AB twice. No selection checks are timed. Each trial requires a
changed selection, one run on disk and exact final values plus the warmup
after clean restart. This checks final state only.

A second series issues 3,200 batches (51,200 inserts or 200 passes over
256 hot keys), with a 1 GiB disk quota instead of 256 MiB and the same
64 MiB memory cap. Each workload uses four matched pairs AB BA BA AB.
After timing, the harness requires a single level-one run with the
EMDADLT2 header and records the merged boundary. Peak server RSS and
CPU refer to the write loop, excluding any remaining background work
at shutdown. A smaller merged boundary leaves a longer tail to replay
on restart. Restart latency is outside the timed interval.

## Reproduction

Use Bash on an isolated disk-backed Linux test host with the pinned images
cached. The build needs Cargo registry access.

```sh
set -eo pipefail
e="$PWD/benchmarks/results/2026-12-14-overlap"
work=$(mktemp -d /var/tmp/emda-overlap.XXXXXXXX)
git archive e9ac6f02 Cargo.lock Cargo.toml src examples tests scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e"/{run.sh,replay.py,review.py} "$e/../2026-12-14-delta-publish/build.sh" "$work/"
cd "$work"
gzip -dc "$e/overlap.patch.gz" | git apply -
shasum -a 256 -c "$e/linux.sha"
sh build.sh
sh run.sh | gzip -n > insert.jsonl.gz
sh run.sh overwrite | gzip -n > overwrite.jsonl.gz
cp replay.py long.py
cp run.sh long.sh
gzip -dc "$e/long.patch.gz" | git apply -
timeout 220 sh long.sh | gzip -n > wide.jsonl.gz
timeout 220 sh long.sh overwrite | gzip -n > hot.jsonl.gz
python3 -B review.py
```

For offline review run `shasum -a 256 -c SHA256SUMS` and
`python3 -B review.py` in the evidence directory.

## Local validation

[macOS arm64 focused tests](tests.log) used the patched tree. The new
`overlap_probe` covers an empty late range, intervening overwrite,
deletion and insertion, a competing publication, and log damage on
either side of capture. The callback executes between capture and replay.
The other suites provide regression checks and do not guarantee they
reached the 56 MiB threshold. One opt-in diagnostic was ignored.

```sh
cargo test --locked --lib checkpoint_store::delta_store::tests
EMDA_OVERLAP=B cargo test --locked --lib checkpoint_store::delta_worker::tests
EMDA_OVERLAP=B cargo test --locked --test checkpoint_delta --test checkpoint_delta_kill --test rc_durability
```

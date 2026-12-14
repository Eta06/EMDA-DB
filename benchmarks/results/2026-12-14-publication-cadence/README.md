# Economy publication intervals under inserts and overwrites

Keep the current 64 MiB threshold. Adding a 32 MiB arm to the
[earlier screen](../2026-12-14-publication-target/) reduced maximum
request time in all 12 matched comparisons. It also moved a second
stall into every trial. The median sum of time in triggering requests
fell by 31% for inserts and 35% for overwrites in paired comparisons.
A smaller sum still leaves callers waiting more often.

| Workload | MiB | Max ms | p99.9 ms | p99 ms | Keys/s | Server CPU ms | Peak RSS MiB |
|---|---:|---:|---:|---:|---:|---:|---:|
| Insert | 64 | 154.37 | 7.53 | 3.81 | 7,247 | 770 | 11.66 |
| Insert | 32 | 55.38 | 50.44 | 4.18 | 6,997 | 736 | 10.43 |
| Insert | 16 | 34.41 | 30.69 | 4.81 | 6,776 | 788 | 10.21 |
| Overwrite | 64 | 143.85 | 5.47 | 3.48 | 7,273 | 736 | 9.73 |
| Overwrite | 32 | 49.17 | 45.86 | 3.40 | 7,995 | 666 | 9.60 |
| Overwrite | 16 | 30.13 | 29.42 | 3.91 | 7,278 | 718 | 9.69 |

All 36 clean restarts verified 299,520 final values plus 36 warmup
keys. All trials hit the shared memory limit. No cgroup OOM occurred.

Medians of six trials. Nearest-rank p99.9 is the second slowest request
per trial. At 32 MiB, paired throughput changed by −0.66% on inserts
and +11.36% on overwrites, winning only four of six overwrite comparisons.
Removing all four possible publication positions from each trial still
left paired p99 higher by 6.86% on inserts and lower by 7.65% on overwrites.
The mixed results do not support a general speed claim.

Even with just 256 distinct keys the control reached a median maximum of
144 ms. Focus the next experiment on overlapping the verified log walk
with incoming writes. Preserve the checks on every byte before installing
a new selection and measure interference with foreground syncs.

## Method

One unsigned Atlas Linux x86-64 release binary from 72d877c3 with a
[disposable patch](probe.patch) that requests earlier publication only in
the tested commit path. The 64 MiB control uses the existing byte limit.
One Python client and server share two pinned CPUs and 64 MiB with swap
disabled. Every launch uses a fresh project and one persistent hybrid TLS
session. Each workload uses all six permutations of the three thresholds.
Compare within a workload. The insert series ran before the overwrite series.

Each process sends a warmup key and 1,024 timed atomic groups of 16 keys
with 4 KiB values from a pool of 256. Inserts use unique keys. Overwrites
cycle through 256 keys 64 times and change every value each pass. The
driver checks that the selection file changed across each predicted
publication request (every 1,016, 508 or 254 batches, starting with
request 1,017, 509 or 255). This check cannot count independent background
merges. Selection reads are outside individual request timers and inside
the throughput interval. Peak RSS is server VmHWM sampled after writing.
CPU is server process time across the write loop including maintenance.

A fresh server reopens each store after clean shutdown and checks every
final value and the warmup. This cannot establish survival after power
loss, intermediate overwrite correctness, concurrent writer latency or
steady-state fold cost. The 16 MiB arm can trigger a three-run merge.

## Reproduction

From the repository root with Bash and both pinned Docker images cached,
use an isolated disk-backed directory on a Linux host with CPUs 2 and 3.

```sh
set -eo pipefail
e="$PWD/benchmarks/results/2026-12-14-publication-cadence"
work=$(mktemp -d /var/tmp/emda-cadence.XXXXXXXX)
git archive 72d877c3 Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e"/{probe.patch,run.sh,replay.py,review.py} "$e/../2026-12-14-delta-publish/build.sh" "$work/"
cd "$work"
git apply probe.patch
sh build.sh
sh run.sh | gzip -n > rows.jsonl.gz
sh run.sh overwrite | gzip -n > overwrite.jsonl.gz
python3 -B review.py
python3 -B review.py overwrite
```

To check the archived results offline, run the last two commands in this
directory after `shasum -a 256 -c SHA256SUMS`. The reviewer prints medians,
paired percentage changes from 64 MiB and counts of strictly lower trials.

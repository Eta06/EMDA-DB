# Distinguishing shared stalls from individual slow writes

The 1,001 ms overwrite in the [integrated comparison](../2026-12-14-integrated-replay/)
finished **before the first background replay could start**. The 938 ms
control outlier also preceded its first foreground publication. The
specific cause remains unknown. Keep the feature opt-in and capture
writer-gate wait, scheduler delay and I/O in a longer independent-process
run. Short runs can miss the shared stalls.

## Bounds on the original samples

[The driver](../2026-12-14-integrated-replay/multi.py) starts a common
wall timer before releasing four waiting threads. It stops after all
four return. Each thread times 800 sequential requests. Lane order and
within-lane durations survive in the raw arrays.

For each lane the difference between wall time and summed call durations
bounds all its unmeasured gaps combined. A call must finish by its
cumulative duration plus that slack. On every lane a call cannot begin
before the sum of its predecessors' durations. Count every such earliest
start through the target's latest finish, including ties, to overestimate
the number of batches submitted. Conversely each call is certainly in
progress between its latest possible start and earliest possible finish
when that interval is positive.

| Overwrite arm | Worst ms | At most this many submissions by finish | Earliest trigger | >50 ms calls certainly before trigger |
|---|---:|---:|---:|---:|
| A foreground | 937.91 | 80 | 1,017 | 35 of 141 |
| C worker | 1,000.99 | 434 | 890 | 15 of 21 |

Each fresh project starts with a warmup write and adds 66,042 bytes per
batch. The 256-key loop stays under the overlay key limit. A admits
1,016 batches before exceeding 64 MiB on the next append. C crosses
56 MiB on the 890th. Even including the entire 58-byte initial file,
434 batches use under 28 MiB. In A pair 0 and C pair 1 respectively,
there are intervals of at least 109 and 134 ms when all four clients
have outstanding requests simultaneously. This places no lower bound
on time spent inside the server. No slow insert could be ruled out by
the same prefix test.

## New clock-aligned diagnostic

The same overwrite workload ran in eight AC/CA pairs on Linux x86-64
with the same 64 MiB two-CPU limit, four threads, Python 3.15.3,
hybrid TLS and 4 KiB values. This build instruments the engine and
client. Use it for interval overlap only. Logging can affect scheduling.

| Arm | Calls | >50 ms | Majority overlap with rollover preparation | Max request ms | Max sync span ms |
|---|---:|---:|---:|---:|---:|
| A | 25,600 | 101 | 96 | 274.68 | 10.90 |
| C | 25,600 | 8 | 0 | 76.16 | 11.48 |

A's worst request overlapped rollover preparation for 225.63 ms.
Each of C's eight long calls contained 8–17 complete calls on other
lanes. No traced phase covered a majority of any of those eight calls.
The one-second stall did not recur. All 16 process kills recovered
the warmup and 256 final values each after file-cache eviction, without
a cgroup OOM. All 24 worker publications completed. This leaves power
loss, concurrent mixed workloads and device cache loss untested.

The [analyzer](analyze.py) checks all 51,200 submission bounds against
observed starts. Times use Linux CLOCK_MONOTONIC relative to driver
start. A span records log offset, entry to commit under the writer
gate, pre-append, pre-sync, post-sync, post-publication and a foreground
rollover flag. Only spans at least 5 ms are saved. Preparation includes
admission and encoding. Sync covers the whole log sync method. Neither
measures device time alone. Each request is classified by the phase
overlapping strictly more than half its duration, summing intervals
across all serialized writes. This identifies concurrency with a phase,
not which writer owns it. Queueing before gate acquisition, worker final
publication, SDK, TLS and scheduler time have no dedicated spans.

## Replay

Use Python 3.10+ for offline review in this directory.

```sh
shasum -a 256 -c SHA256SUMS
python3 -B test_bounds.py
python3 -B bounds.py
python3 -B analyze.py
```

Capture on a disposable Linux host with CPUs 2 and 3 and the pinned
images cached. From the repository root in Bash:

```sh
set -eo pipefail
e="$PWD/benchmarks/results/2026-12-14-replay-timing"
work=$(mktemp -d /var/tmp/emda-timing.XXXXXXXX)
git archive 01ec6f82 Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e"/../2026-12-14-{delta-publish/build.sh,overlap-multi/multi.sh,integrated-replay/multi.py} "$work/"
cd "$work"
gzip -dc "$e/timing.patch.gz" | git apply -
gzip -dc "$e/driver.patch.gz" | git apply -
sh build.sh
timeout 640 sh multi.sh overwrite | gzip -n > timing.jsonl.gz
```

The analyzer pins the archived unsigned server digest. Check any new
build and its inputs separately before comparing runs.

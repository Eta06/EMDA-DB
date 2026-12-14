# Bounded background replay and restart after SIGKILL

Retain the slot prototype for further testing. Across all 12 comparisons
against the synchronous control it reduced the worst observed batch delay.
It recovered every final value after a process kill and cut the insert
memory overhead of the earlier prototype. Both workloads still used more
write-loop peak RSS than the synchronous control in every comparison.

| Workload | Replay | Max ms | p99 ms | Keys/s | Write peak MiB | Restart peak MiB | First read ms |
|---|---|---:|---:|---:|---:|---:|---:|
| Insert | A synchronous | 164.21 | 4.98 | 6,252 | 11.86 | 11.15 | 568.49 |
| Insert | B tree | 22.93 | 4.53 | 6,924 | 12.81 | 11.33 | 545.79 |
| Insert | C slots | 23.52 | 4.31 | 7,402 | 12.10 | 11.45 | 523.71 |
| Overwrite | A synchronous | 155.00 | 3.89 | 7,156 | 9.70 | 8.93 | 496.22 |
| Overwrite | B tree | 14.76 | 4.64 | 7,014 | 9.85 | 9.01 | 475.96 |
| Overwrite | C slots | 13.34 | 3.58 | 8,145 | 9.94 | 8.86 | 475.30 |

Medians of six processes per row, with one merge each. All 36 processes
were killed after the write loop. Their replacements verified 926,208
final values and 36 warmup values. All trials hit the memory limit with
zero cgroup OOM events. The archive records the write loop, diagnostics
and successful recovery checks. It cannot establish power-loss durability.

- **Memory.** Relative to B, C lowered insert peak RSS in six of six
  comparisons (paired median −5.56%). Overwrite peak RSS was mixed
  (three of six lower, +0.13%). The hot set has only 256 keys.
- **Latency.** Relative to A, C reduced paired maximum delay by 85.12%
  on inserts and 91.39% on overwrites. Its p99 was lower in four of six
  trials per workload. Insert p99.9 was worse than B in five of six
  trials. At 3,200 requests p99.9 is the fourth slowest call.
- **Recovery.** C left median tails of 23.84 and 23.05 MiB versus
  9.57 MiB on A. Time to the first authenticated read was lower in six
  insert pairs and four overwrite pairs. Write-loop plus restart time
  fell in five and six respectively. This leaves cold-cache startup,
  equal-boundary cost and long-term merge frequency unresolved.

No server default changes. Before integration, account for pinned memory
and disk headroom, quantify repeated folds and cancellation, and test
the background worker against concurrent writers, full chains, shutdown,
read failures and constrained quotas. The probe does no advance workspace
admission beyond its slot bound. It requests work from only one commit path.

## Experiment

Use one Linux x86-64 release binary built from 6ad008b4 plus
[probe.patch.gz](probe.patch.gz). The build is unsigned. The probe is
confined to the experiment.

- A uses foreground replay at the 64 MiB suffix limit.
- B uses the [earlier overlap algorithm](../2026-12-14-overlap/). Crossing
  56 MiB in the batch path wakes a worker. It captures a committed boundary
  and replays to that boundary outside the writer gate into a second map.
- C shares the keys via Arc and captures a sorted array of expected
  locations under the gate. Each slot remembers whether the last operation
  for its key matches. The first walk checks every captured slot. The
  worker reacquires the gate, checks for a stale generation or selection
  and expands the array backwards against the current overlay. New or
  changed slots require a match during the late walk. A missing original
  key is an error, including a missing tombstone. Both walks use the same
  record validation and continuing SHA-256. At most 16,384 slots of at
  most 40 bytes each are requested (640 KiB before allocator overhead).
  This excludes pinned keys, worker stack, I/O buffers and all other state.

Both workers hold the gate through the final walk, comparison, staging
and publication. The normal hard-limit path remains available. Missing
worker reports, a stale result or the wrong merged boundary fail review.
The timing experiment covers successful overlap only.

Each workload runs all six permutations of A, B and C. One Python TLS
session performs a warmup put then 3,200 acknowledged groups of 16
four-KiB values, sharing two pinned CPUs and a 64 MiB cgroup with the
server on Atlas. The project disk quota is 1 GiB. Inserts write 51,200
distinct keys. Overwrites cycle through 256 keys 200 times, changing
their values each pass. The two workloads run separately.

Immediately after collecting write-loop CPU and server VmHWM the client
kills the server with SIGKILL and requires exit by signal 9. Each trial
requires one level-one run after three publications, a changed selection
and exact final state after restart. The first-read timer starts before
process launch and ends after TLS setup and checking the warmup value.
The restart peak is VmHWM at that point. Timing excludes final readback
and shutdown. The combined time adds the write loop and first-read
intervals. OS caches survive. No independent observer, storage power loss,
concurrent clients, near-full quotas or repeated folds were exercised.

## Local regression checks

[macOS arm64 tests](tests.log) include the slot model over 256 initial
key sets, capture and late corruption, a competing publication and
delta maintenance and quota suites. One optional diagnostic was ignored.
The [separate injection patch](kills.patch.gz) adds five deterministic
[process loss checks](kill.log). A callback appends a replacement, a
deletion and an empty value after capture. Each child must exit by signal
9. Recovery requires the exact state, then a new write, publication and
second reopen. Three kills before manifest replacement recovered the old
selection and two after replacement recovered the new one. The tests
exercise the private publication path, without a production worker race.

## Reproduction

From the repository root with Bash, Git, the pinned Docker images and
an isolated disk-backed Linux host with CPUs 2 and 3 available, run

```sh
set -eo pipefail
e="$PWD/benchmarks/results/2026-12-14-overlap-slots"
work=$(mktemp -d /var/tmp/emda-slots.XXXXXXXX)
git archive 6ad008b4 Cargo.lock Cargo.toml src examples tests scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e"/{long.py,long.sh,review.py} "$e/../2026-12-14-delta-publish/build.sh" "$work/"
cd "$work"
gzip -dc "$e/probe.patch.gz" | git apply -
sha256sum -c "$e/inputs.sha256"
sh build.sh
timeout 640 sh long.sh | gzip -n > wide.jsonl.gz
timeout 640 sh long.sh overwrite | gzip -n > hot.jsonl.gz
python3 -B review.py
```

For local tests in a fresh patched tree before applying kills.patch.gz, run

```sh
EMDA_OVERLAP=C cargo test --locked --lib checkpoint_store::delta_
EMDA_OVERLAP=C cargo test --locked --test checkpoint_delta --test checkpoint_delta_kill --test rc_durability
gzip -dc "$e/kills.patch.gz" | git apply -
cargo test --locked --lib overlap_process_loss -- --nocapture
```

For offline review in this directory run `shasum -a 256 -c SHA256SUMS`
and `python3 -B review.py`. Each output row shows medians for A, B and C,
then median paired percentage changes for C versus A and C versus B,
each followed by the number of strictly lower trials.

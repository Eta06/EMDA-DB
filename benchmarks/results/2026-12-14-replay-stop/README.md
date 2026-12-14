# Cancellation immediately after capturing an economy replay

A pause or shutdown can now discard speculative work before reading
the captured suffix. The following timings isolate the **earliest**
cancellation point. They do not estimate worker join time, normal write
latency or the worst delay when a stop arrives during I/O.

| Release build | Median time from capture to skipped replay |
|---|---:|
| [11bc64c4](base.txt) | 24.417 ms |
| [With cancellation polling](new.txt) | 1.750 µs |

macOS arm64, rustc 1.100.0. Each process wrote seven 8 MiB values to
the same key, then requested cancellation at the capture callback ten
times on that one-key overlay. Raw columns are marker, zero-based trial
and elapsed ns. The baseline finished replay before checking for
cancellation. Both builds skipped publication ten times, then completed
an uncancelled publication, reopened and checked the final value.
One process per revision, baseline first, with unrelated builds and
tests running. The effect is avoiding a full scan at a known boundary.
The callback uses a local flag and excludes worker scheduling and mutex
costs. The recorded microseconds should not be used as a service target.

The permanent regression test
`cancelled_replay_discards_partial_digest_and_rechecks_unvisited_bytes`
covers both polling thresholds partway through the scan. A cancelled
attempt must stop before reading a damaged later record. An uncancelled
retry must reject it. Foreground replay, final publication, durability
barriers and default worker configuration are unchanged.

Run from the repository root. Use a fresh absolute scratch directory
and the revision introducing this probe.

```sh
set -eu
work=$(mktemp -d)
d=benchmarks/results/2026-12-14-replay-stop
sh "$d/run.sh" "$work" 11bc64c4
sh "$d/run.sh" "$work" "$(git log --diff-filter=A -1 --format=%H -- "$d/probe.rs")"
cargo test --offline --locked --lib checkpoint_store::delta_
```

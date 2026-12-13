# Economy atomic write latency across the first delta publication

**The longest stall occurred before the request's V3 witness sync.**
In all 32 trials the slowest of 1,024 requests was group 1,017. The
median maximum exceeded 100 ms in every arm. The same pattern appeared
with recording off. The earlier p99 increase did not consistently repeat.
Keep the maximum and p99 as separate performance risks.

A uses c4ade235, B uses da82ed22, each with its matching Python SDK.
Uppercase arms record sync times. Lowercase arms are controls. Values
below are medians across eight trials per arm. All 524,288 keys matched
after restart. All 16,384 traced requests enclosed one V3 witness sync.

| Arm | Keys/s | p50 ms | p99 ms | Max ms | Before sync at max ms | Sync at max ms | p99 excluding max ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| A | 8,147 | 1.79 | 3.23 | 105.20 | 103.58 | 1.16 | 3.14 |
| B | 8,089 | 1.79 | 3.11 | 105.45 | 104.01 | 1.15 | 3.08 |
| a | 8,269 | 1.76 | 3.18 | 107.07 | — | — | 3.10 |
| b | 8,781 | 1.66 | 2.74 | 104.49 | — | — | 2.72 |

Measured sync accounts for 11.9% (A) and 11.3% (B) of excess time
in the slowest eleven requests, using the definition below. Removing
the maximum from each trial and recomputing both means gives 77.2%
and 74.8%. This describes a different set of requests. It does not
explain the earlier difference between builds. B's paired median p99
change versus A was +1.4%, with four wins. In the controls it was
−12.8% with five wins. Recording versus control moved B's paired p99
by +10.1%. Do not treat the diagnostics as precise production timings.

## Separate publication check

[Six additional runs](boundary.jsonl) inspect log length and the count
of delta files after each acknowledgement, outside the request timer.
Both versions gave the same positions. Each maximum coincided with
the only transition from zero to one run. The [commit path](../../../src/checkpoint_store/commit.rs)
publishes a delta before appending the next batch when a
[suffix limit](../../../src/recovered_view.rs) is reached.

| Value bytes | Groups | Slowest group | Trigger |
|---:|---:|---:|---|
| 3,584 | 1,184 | 1,024 | 16,384 distinct keys including one warmup key |
| 4,096 | 1,024 | 1,017 | 64 MiB suffix |
| 6,144 | 704 | 680 | 64 MiB suffix |

The 3,584-byte pilot initially checked only the byte threshold and
failed that assertion. The rerun covers the key threshold too.
The first publication includes log replay, digest verification and
file operations whose separate costs were not timed. Only the log
witness sync is measured here. A follow-up should time those publication
stages before changing scheduling or memory limits.

## Scope

The [earlier comparison](../2026-12-14-paired-tls/) motivated this
diagnostic. Both arms use modified Linux x86-64 development binaries.
[Instrumentation](instrument.py) runs only in a disposable export.
It wraps the Linux V3 witness call to File::sync_all with CLOCK_MONOTONIC
reads. It retains the result and records timestamps in memory after the
call. The process writes the events to a private file at normal exit.
It does not change the order of writes, sync or acknowledgement.
The control mode runs the same executable with recording disabled.
The build still includes a conditional check. These timings cannot
qualify a shipped artifact or prove physical power-loss durability.

The shared container has 2 CPUs, 512 MiB, no extra swap and only
loopback networking. Each deployment creates an economy project with
a 256 MiB quota, opens a hybrid TLS session, warms it with one write
and issues 1,024 sequential kv_put_many calls. Each group contains 16
new keys with deterministic 4 KiB values. The process stops cleanly
and a new process reads back every value. Python measures the calls
with the same Linux monotonic clock. Each arm occupies each position
twice in eight rounds.

The reviewer requires exactly one full V3 sync inside each timed
request. It excludes startup, warmup and shutdown events outside
the loop. For each trial, the tail consists of the 11 slowest requests
including the nearest-rank p99. Sync excess is the difference between
mean sync time for these requests and mean sync time for all requests,
divided by the same difference in request times. A negative residual
difference can make this share exceed 100%. The remainder includes
everything outside that call, including the preceding xattr update,
encoding, TLS, queueing and scheduling. Its p99 is calculated directly
from per-request differences. Sync wall time includes filesystem work
and scheduling stalls. It does not isolate device latency.

## Verification and reproduction

Run `shasum -a 256 -c archive.sha256`, `python3 review.py` and
`python3 -m unittest test_review` in the report directory. For each
comparison the reviewer prints the median of eight within-round ratios
minus one as a percentage and the number of rounds with a lower value.
For throughput a higher value is better.

For a fresh run on a disk-backed Linux host with the pinned images
cached, start at the repository root. The build downloads locked
dependencies. Only run instrument.py in a disposable export.

```sh
set -eu
e=benchmarks/results/2026-12-14-atomic-sync
out=$(mktemp -d /var/tmp/emda-syncpair.XXXXXXXX)
git archive c4ade235 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python scripts deploy/harbor | tar xf - -C "$out"
git show da82ed22:src/remote/wire_hex.rs >"$out/candidate.rs"
git show da82ed22:sdk/python/emda_db.py >"$out/candidate.py"
cp "$e"/*.py "$e"/*.sh "$out/"
cd "$out"
python3 instrument.py
sh build-pair.sh >build.log 2>&1
tail -4 build.log >SHA256SUMS
sha256sum -c SHA256SUMS
sh run.sh >results.json
gzip -n results.json
sh boundary.sh >boundary.jsonl
python3 review.py
```

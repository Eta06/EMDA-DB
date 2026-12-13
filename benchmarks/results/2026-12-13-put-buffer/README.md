# Reuse the request buffer for KV PUT

The ordinary and economy server now consume the parsed value string for
both KV PUT and compare-and-put. The first 512 decoded bytes or fewer
use a fixed stack buffer because input and output overlap. Later steps
read twice as far into the allocation as they write. Output ends at or
before the next input position. Each chunk checks both lowercase hex
digits before the caller can submit any mutation. An invalid suffix
discards the entire private buffer.

For a nonempty N-byte value this removes the extra N-byte vector allocation
at decode time. The original string allocation stays live until the store
call returns. The queue and log still make their own copies. No wire,
storage, admission, sync or acknowledgement rules changed. The allocation
saving does not predict process RSS or disk latency.

## Outcome

The isolated 64-byte decoder took 32.2% less time in paired macOS trials
and 12.1% less on Linux. At 4 KiB the changes were −10.3% and −2.4%.
The complete TLS run verified all 46,080 timed writes and 2,048 warmups
after restart. At 64 KiB throughput rose 4.6% on ordinary and 5.1% on
economy, with five wins in eight pairs for each. This short run cannot
establish a general throughput gain. In particular, ordinary 1 KiB
throughput fell 3.3% and ordinary 64 B p99 rose 1.7% within pairs.
The latter rose 11% when comparing independent medians.

A second ordinary series verified another 16,384 timed writes and 512
warmups. At 64 B and 1 KiB the paired throughput changes were −0.9%
and −0.3%, with p99 up 0.7% and 2.8%. The independent 64 B p99 change
fell below 1%. The smaller p99 increases warrant monitoring. Keep the
change for its bounded allocation saving. It does not close the
[mixed-workload write gap](../2026-12-13-pinned-kv/).

## Measurement

[Results](summary.md) compare afc1b244 with the source in this commit.
The decoder probe includes cloning and dropping the input string in each
arm. Each size rotates through the old borrowed function, the refactored
borrowed function and the consuming PUT path. The probe compares the entire
decoded value before each timed loop, then runs the same input repeatedly.
Results are medians of 12 trial means. Paired changes are medians of the
within-trial ratios. Linux ran on Atlas x86-64 in a single-CPU 512 MiB
container. macOS ran natively on Apple silicon.

The [TLS driver](../2026-12-12-put/writes.py) used one persistent client
per size on macOS. Eight pairs alternated build order, with fresh stores
for every process, 16 warmups per cell and a clean restart before reading
all keys back. Both arms used the same Python SDK. The server and client
share the machine. The first baseline run overlapped local Rust checks
and a short integration test ran during the series. No kernel or device
cache was cleared. The timings include real syncs and scheduling variation.
They do not measure concurrent writers or Linux TLS.

## Replay

From the repository root, use the implementation commit and a checkout
with the baseline in local history. Use a disposable directory on each
host. The pinned Rust image for Linux was
`rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.

```sh
set -eu
r=benchmarks/results/2026-12-13-put-buffer
lab=$(mktemp -d)
sh "$r/prepare.sh" "$lab/check"
cp "$r/run.sh" "$lab/"
(cd "$lab/check" && sh ../run.sh) > "$lab/probe.log"
python3 "$r/summary.py" "$lab/probe.log"
python3 "$r/summary.py" | diff -u "$r/summary.md" -
```

Build each arm using Rust 1.100.0 and
`cargo build --locked --release --features server,packed-sql --bin emda-server`.
Place the binaries at old/server and new/server under the lab directory
and copy sdk/python/emda_db.py into the same relative path in both arms.

```sh
PYTHONPATH="$PWD/scripts:$PWD/benchmarks/results/2026-12-12-payload" \
  python3.15 -B benchmarks/results/2026-12-12-put/writes.py \
  "$lab/old" "$lab/new" > "$lab/raw.jsonl"
```

For the separate small ordinary repeat, change the driver copy's CASES
to `[(64, 512), (1024, 512)]` and `for profile in token:` to
`for profile in ("ordinary",):`. Keep all eight pairs and the same two
executables. Save that run separately as repeat.jsonl.

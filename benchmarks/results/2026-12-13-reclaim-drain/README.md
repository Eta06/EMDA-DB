# Economy reclaim admission under write load

This measures the entire admin request over hybrid TLS, including staging,
verification, directory synchronization, replacement and reopening. The change
only affects admission and draining. The baseline is 3ef3e2a2. B uses the same
tree with this revision's src/bin/emda_server/project.rs. Its SHA-256 is
`7505c8de2a875be8750a78c30120764e0437b63c8321b11c9c33b3c722c10e46`.

A polled outstanding leases every 5 ms. B starts at 100 µs, doubles to a
5 ms ceiling and caps requested sleeps at the remaining time. B preserves
the original request deadline through lock acquisition and checks it again
before accepting a drained project. Slow leases can cost more wakeups, and
a particular release can land just after a poll. Neither policy adds a
notification on ordinary read or write completion.

## Method

Each host ran ABBABAAB, with a four-writer case then a no-writer control
in separate fresh directories for each letter. Each trial wrote four
64-byte values and requested 32 zero-grant reclaims separated by 5 ms.
Each writer used a persistent connection, overwriting a separate key with
a monotonically increasing revision. Both arms enabled a 500 ms reclaim
wait. Every recorded admin response had four live keys. A refusal, failed
clean restart or mismatch on any key after restart aborts the run.

The aggregate median is the median of four process medians. The p95 is
nearest rank over 128 requests. Times are milliseconds. Writer counts vary
with scheduling. The control measures fixed costs on a tiny set. These runs
do not measure scan cost on a large project, load at the 64 MiB limit,
crash recovery or volume wear.

## Results

| Host | Writers | A median | B median | A p95 | B p95 | A/B writes |
|---|---:|---:|---:|---:|---:|---:|
| Atlas Linux x86-64 | 4 | 33.039 | 26.544 | 40.855 | 42.294 | 1,568 / 1,598 |
| Atlas Linux x86-64 | 0 | 27.217 | 27.687 | 36.163 | 37.880 | 0 / 0 |
| macOS arm64 | 4 | 147.288 | 146.897 | 167.426 | 175.147 | 1,048 / 1,017 |
| macOS arm64 | 0 | 140.350 | 140.052 | 166.587 | 161.597 | 0 / 0 |

With writers, B had a 19.7% lower median on Atlas and a nearly unchanged
median on macOS. The loaded p95 rose on both hosts. On Linux B won three
of four adjacent pairs. The third B trial also had a slower control.
A 6.5 ms difference exceeds one nominal baseline poll. Scheduling,
storage and host load can affect these results. The experiment does not
isolate drain time or establish a general speedup. All 1,024 reclaims
and 32 final-state checks completed.

## Reproduction

From this checkout on a Linux Docker host with the pinned images cached,
use a new disposable directory on disk. linux.sh runs the client and server
together with two CPUs, 128 MiB total and no swap. The test container has
only loopback networking. The build container needs Cargo registry access.

```sh
r=benchmarks/results/2026-12-13-reclaim-drain
work=$(mktemp -d)
git archive 3ef3e2a2 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python | tar -xf - -C "$work"
cp "$work/src/bin/emda_server/project.rs" "$work/A.rs"
cp src/bin/emda_server/project.rs "$work/B.rs"
cp "$r/probe.py" "$r/linux.sh" "$work/"
(cd "$work" && sh linux.sh > linux.jsonl)
```

On macOS arm64 use native release builds of the same two revisions
(`cargo build --locked --release --features server,packed-sql --bin emda-server`).
Pass their paths in baseline, candidate order. The client used Python 3.15.
There was no container resource limit on macOS.

```sh
PYTHONPATH=sdk/python python3.15 -B "$r/probe.py" "$A" "$B" ABBABAAB > "$work/mac.jsonl"
python3 -B "$r/summary.py"
```

The last command validates and summarizes the archived files. To analyze
fresh results, copy summary.py next to both new JSONL files and run that copy.

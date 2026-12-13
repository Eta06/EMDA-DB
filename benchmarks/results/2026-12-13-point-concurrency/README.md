# Checkpoint point reads overlapping writes

We retained the shorter guard for improved overlap on the 64 MiB Linux
workload. PUT p50 fell in all six pairs and elapsed time fell in five.
At 256 MiB the PUT p99 median increased 5.29%, with regressions in four
of six pairs. Do not extrapolate a universal latency gain.

Across the mixed trials 2,304,000 reads matched and 24,000 acknowledged
writes matched on reopen. Another 720,000 one-reader control results
matched. No Linux OOM events. The Linux probe SHA-256 was
`5386811d1da10615077e5ff13a3c6323be64ddeb68f3231ff8c1c25fbd52d270`.

## Scope

A is c4c817ba. B resolves the latest location and checks the response
size under the state guard, then retains the log by reference and drops
the guard before reading and CRC-checking committed bytes. Inline
values return immediately. The direct read admission permit stays live.
Both arms keep the guard for index I/O. This differs from the earlier
[bulk experiment](../2026-12-13-bulk-concurrency) where one request
could hold the lock over hundreds of payloads.

Each row below compares medians of six processes per arm, in three ABBA
cycles. Each process reads from a reclaimed economy store with the
default 8 MiB block cache, seeded 16-byte keys and 64-byte values
containing the original key ordinal. Four threads check each GET and
a fifth writes disjoint keys. Each process reopens its private copy and
checks every write. Elapsed time includes the threaded workload and its
barriers, excluding open and verification on reopen. The mixed GET
percentiles pool the four readers within each process.

Both experiments use embedded Rust calls. They do not test TLS, a
server queue, inline data, a crash or an unbounded arrival rate.
The macOS and Linux schedules differ. Compare A and B within each row.

## macOS arm64

Rust 1.100.0, release builds. Each reader makes 40,000 calls and the
writer inserts 400 keys, sharing only a start barrier. Overlap can end
before the last write. The 500,000-key fixture fits in host memory.

| Metric | A | B |
|---|---:|---:|
| Elapsed s | 1.5436 | 1.5439 |
| PUT p99 µs | 4157.92 | 4163.23 |
| GET p99 µs | 30.44 | 29.73 |
| Wide GET/s, one reader | 171,180 | 168,327 |
| Hot GET/s, one reader | 2,164,115 | 2,151,616 |

Wall time was essentially flat. The separate one-reader control used
20,000 calls each for warmup, wide and hot (64 keys), with identical
hit and miss counts. Throughput fell 1.67% wide and 0.58% hot. These
small differences on a shared host may include scheduling noise.

## Linux x86-64

A single instrumented release executable selects A or B once per
process. Each trial starts with a private copy of a million-key fixture
and zero resident pages in its large files before open. Containers have
two CPUs, no swap and no network. At each of 800 barriers each reader
issues five GETs. The writer waits 80 µs after the barrier before
timing one PUT. This encourages overlap without guaranteeing ordering.

| Limit | Metric | A | B | Change |
|---|---|---:|---:|---:|
| 64 MiB | Elapsed s | 1.240 | 1.091 | −11.97% |
| 64 MiB | PUT p50 µs | 1261.9 | 1050.3 | −16.77% |
| 64 MiB | PUT p99 µs | 2544.1 | 2084.9 | −18.05% |
| 64 MiB | GET p50 µs | 232.2 | 219.9 | −5.28% |
| 64 MiB | GET p99 µs | 640.7 | 527.5 | −17.66% |
| 256 MiB | Elapsed s | 0.953 | 0.948 | −0.54% |
| 256 MiB | PUT p50 µs | 959.7 | 932.3 | −2.85% |
| 256 MiB | PUT p99 µs | 1900.6 | 2001.2 | +5.29% |
| 256 MiB | GET p50 µs | 43.4 | 42.1 | −3.08% |
| 256 MiB | GET p99 µs | 170.3 | 153.1 | −10.11% |

The per-process PUT and GET p99 results at 64 MiB each improved in
four of six pairs. Percentages use unrounded medians. Wall time includes
the writer delay. The PUT samples exclude it.

## Reproduction

Run `python3 -B analyze.py` here to check the archived samples. Mixed
latencies in the raw files are nanoseconds and elapsed times are seconds.
The single-reader control uses microseconds and reads per second.

For a new run start in the repository root on each machine. Use a
disposable lab and pre-cache the pinned images on Linux.

```bash
set -eu
r=benchmarks/results/2026-12-13-point-concurrency
lab=$(mktemp -d)
git archive c4c817ba Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$lab"
cp "$r"/*.patch.gz "$r"/{linux,run,analyze}.py "$lab/"
cp benchmarks/results/2026-12-13-bulk-concurrency/build.sh "$lab/"
cp benchmarks/results/2026-12-13-page-groups/pages.py "$lab/"
cd "$lab"
```

On macOS with APFS clones, use a private build directory.

```bash
export CARGO_TARGET_DIR="$lab/target" CARGO_INCREMENTAL=0
gzip -dc mac.patch.gz | git apply -
cargo build --locked --release --example economy_index_bench
cp target/release/examples/economy_index_bench A
gzip -dc point.patch.gz | git apply -
cargo build --locked --release --example economy_index_bench
cp target/release/examples/economy_index_bench B
mkdir data
./B economy data 500000 prepare
./B economy data 500000 reclaim
python3 -B run.py > report.jsonl
```

On Linux use a private lab on disk with Docker bind mount access.
The builder downloads locked dependencies.

```bash
gzip -dc linux.patch.gz | git apply -
sh build.sh mixed
python3 -B linux.py --prepare
python3 -B linux.py > linux.jsonl
```

Copy both output files to the same directory as the analyzer and run
it again. Keep the two originals separate from new measurements.

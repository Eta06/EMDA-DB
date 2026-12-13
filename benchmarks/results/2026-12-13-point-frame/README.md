# Direct encoding of single-key TLS replies

The server now encodes a present value directly into the final framed
buffer. This removes the intermediate hex string, its UTF-8 and hex
validation passes and a copy of twice the value length. Empty values
remain empty strings and absent keys remain JSON null. The storage read
limit, response length check and deadline check still apply.

Medians over 12 processes per arm, in microseconds per GET. CPU includes
server user and system time. Latency includes the local Python SDK.
The final column counts pairs with lower server CPU per GET.

| Profile | Bytes | CPU before → after | p50 before → after | p99 before → after | CPU wins |
|---|---:|---:|---:|---:|---:|
| Ordinary | 64 | 6.79 → 6.86 | 21.06 → 20.75 | 47.42 → 44.62 | 9/12 |
| Economy | 64 | 6.73 → 6.85 | 20.50 → 21.10 | 41.56 → 45.25 | 5/12 |
| Ordinary | 4096 | 9.68 → 8.79 | 29.87 → 28.06 | 57.44 → 49.94 | 10/12 |
| Economy | 4096 | 9.50 → 8.74 | 29.65 → 28.52 | 59.67 → 49.33 | 12/12 |
| Ordinary | 65536 | 41.71 → 35.60 | 160.13 → 154.27 | 264.44 → 250.29 | 12/12 |
| Economy | 65536 | 41.84 → 36.02 | 161.35 → 155.24 | 242.06 → 239.73 | 12/12 |

All 184,320 timed reads matched. At 64 KiB, median CPU per GET fell
14–15% and p50 latency fell about 4% in both profiles. At 64 bytes
there is no consistent improvement. Economy p99 at 64 bytes rose 8.9%
by median, with five of twelve pairs improving. Tail comparisons varied
across runs on this shared Mac. This checks a warm set of eight keys
per size with a single persistent TLS client. It cannot establish Linux
throughput, resident memory, cold reads or concurrent write performance.

## Reproduction

Build both revisions with `cargo build --release --locked --features server,packed-sql --bin emda-server`.
The baseline was built from 2ba662ff with identical server sources to
7008c128. The candidate uses the changes in this commit. Use the same
Python SDK and the updated driver for both. The three raw reports record
binary and SDK hashes, platform and TLS versions. Each runs four pairs,
alternating build order and reversing profile order halfway through.
The CPU sample excludes writes and preflight reads.

```sh
for suffix in '' 2 3; do
  python3.15 -B -m scripts.benchmarks.kv_wire_ab "$BEFORE" "$AFTER" > "point-wire$suffix.json"
done
```

Run `python3 summarize.py` beside the macOS reports to print CPU, p50
and p99 medians, relative differences and pair counts.

## Linux repeat under concurrent load

On AtlasServer the [baseline package](../2026-12-13-package-recovery/README.md)
and a release build of 2f63683d were compared over 12 additional pairs.
All 184,320 timed reads matched. Client and server shared a two-CPU,
256 MiB container with swap disabled. The host also ran both mixed
endurance tests. This comparison has no Linux process CPU samples.

| Profile | Bytes | p50 µs before → after | p99 µs before → after | p99 wins |
|---|---:|---:|---:|---:|
| Ordinary | 64 | 134.04 → 134.30 | 392.87 → 364.66 | 7/12 |
| Economy | 64 | 127.12 → 131.55 | 383.95 → 389.38 | 5/12 |
| Ordinary | 4096 | 176.47 → 175.67 | 445.01 → 463.14 | 4/12 |
| Economy | 4096 | 169.98 → 176.19 | 369.07 → 411.25 | 5/12 |
| Ordinary | 65536 | 832.01 → 794.83 | 1496.85 → 1403.94 | 8/12 |
| Economy | 65536 | 832.77 → 798.45 | 1572.73 → 1339.41 | 9/12 |

Both profiles had lower 64 KiB p50 in nine pairs. Small-value results
were mixed. In particular, economy 4 KiB p99 rose 11.4% by median.
Repeat without concurrent endurance traffic before attributing that
difference to the encoding change.

To reproduce, use a private disposable Linux directory with the exact
baseline under `package/`, an export of 2f63683d under `point/`, the
populated Cargo home under `cargo/` and both pinned images available.
Run `sh run-linux.sh` from that directory. The script builds offline
and writes to `target/` and three JSON files in the working directory.
Run `python3 summarize.py --linux` beside those reports.

## Linux repeat after the endurance jobs ended

The same two binaries ran 24 pairs on the shared machine after the
hour-long workloads ended. Other services could still use the host.
All 368,640 timed GETs matched. Run
`python3 summarize.py --after-soak --order` for medians in µs and
paired relative differences split by which binary started first.
The script in `after-soak/` called its output directory `quiet/`.

| Profile | Bytes | p50 | p99 | Lower candidate p99 |
|---|---:|---:|---:|---:|
| Ordinary | 64 | 100.30 → 106.31 | 223.22 → 237.77 | 7/24 |
| Economy | 64 | 98.16 → 108.52 | 221.46 → 246.37 | 5/24 |
| Ordinary | 4096 | 141.27 → 135.09 | 271.22 → 269.11 | 11/24 |
| Economy | 4096 | 140.13 → 147.70 | 270.49 → 278.90 | 11/24 |
| Ordinary | 65536 | 710.43 → 692.99 | 1098.55 → 1097.50 | 13/24 |
| Economy | 65536 | 731.03 → 694.05 | 1115.79 → 1089.25 | 13/24 |

64 KiB p50 fell in 16 of 24 pairs in each profile. Economy 4 KiB p99
rose 3.1%, with opposite directions across starting orders. At 64 bytes
economy p99 rose 11.2%, with a positive median paired change in both
orders. This warrants a separate check on the release binaries.

## Interleaved encoder diagnostic on Linux

A disposable build of 2f63683d alternated encoders on each present GET
within one TLS session. The old arm builds a JSON hex string and uses
the previous general response fast path. The new arm builds the frame
directly. Both share the current request handler, bounds check and a
test-only thread-local counter. Arm labels follow the deterministic
counter schedule, with one session per thread and no absent reads.

Twelve fresh processes alternated ABBA and BAAB, reversing profile
order every two processes. Each quartet read one key, cycling among
eight keys. Each session had 128 warmups then 8,000 timed reads
(1,024 for 64 KiB). All 408,576 timed values matched. The table gives
medians of per-process client latencies in µs. Each 64 KiB arm has
only 512 observations per process, so its p99 is sensitive to a few delays.

| Profile | Bytes | p50 | p99 | Lower direct p99 |
|---|---:|---:|---:|---:|
| Ordinary | 64 | 101.70 → 100.83 | 236.02 → 231.07 | 8/12 |
| Economy | 64 | 103.64 → 103.84 | 236.19 → 232.27 | 7/12 |
| Ordinary | 4096 | 139.43 → 137.64 | 288.60 → 286.92 | 6/12 |
| Economy | 4096 | 147.31 → 144.76 | 287.57 → 289.79 | 7/12 |
| Ordinary | 65536 | 732.00 → 691.33 | 1124.76 → 1064.19 | 8/12 |
| Economy | 65536 | 687.23 → 644.25 | 1134.28 → 1076.15 | 9/12 |

At 64 KiB the direct path lowered p50 in all 12 processes per profile.
The 64-byte economy p99 increase did not recur within the same process.
This narrows the question to differences between whole builds, workloads
or run conditions. It cannot rule out a regression in a shipped binary.
Keep the direct encoder and repeat the separate-binary check on an
isolated host before making a small-value latency claim.

Run `python3 paired/analyze.py` to verify the archived counts and
recompute the table. For a fresh run, copy the contents of `paired/`
to a disposable Linux directory with a clean export of 2f63683d at
`point/`, a populated offline Cargo home at `cargo/` and the pinned
images available. Run `sh build.sh` once, then `sh run.sh` there.
The build patches only that export. The analyzer pins the recorded
server and SDK digests, so check any new build digest independently.

## Linux 64-byte whole-build comparison with CPU affinity

We retained the direct encoder. The earlier 11.2% economy p99 increase
did not recur with interleaved processes and fixed virtual CPUs. The
ordinary p99 increased slightly. Neither profile shows a reliable
small-value speedup. Repeat this check on the release artifacts.

Both releases were rebuilt in the same container path, using the same
Rust image, build flags and dependency cache. Only the server project
and protocol sources differed under `src/`. These are fresh builds of
2ba662ff and 5310def6, not the executables from the after-soak series.
[Raw results](affinity/results.jsonl) contain the SDK and binary digests.

Two independent servers ran on one virtual CPU. The client ran on the
other. Both used fresh stores and the same ephemeral TLS certificate.
Each profile used one persistent session per server. After 256 warmup
reads per session, 24 quartets of 128-request bursts followed ABBA or
BAAB order. Each burst cycled through eight keys and checked every value.
All 786,432 timed GETs matched across 32 trials. Sixteen trials compared
the builds. Sixteen controls used identical binaries in both positions,
eight with each build. The container shared a 256 MiB limit between the
client and servers. This test does not characterize memory pressure at
64 MiB or isolate the host from other workloads.

| Profile | Metric | Before µs | After µs | Median paired change | Lower after | Same-build control change |
|---|---|---:|---:|---:|---:|---:|
| Ordinary | p50 | 105.06 | 105.30 | +0.05% | 8/16 | −0.38% |
| Ordinary | p99 | 239.69 | 242.42 | +1.21% | 5/16 | +0.32% |
| Economy | p50 | 102.90 | 106.47 | +0.98% | 6/16 | −1.76% |
| Economy | p99 | 243.41 | 230.54 | −2.74% | 11/16 | −1.41% |

Times are medians of per-process percentiles. Changes are medians of
within-trial ratios minus one. Each p99 uses 6,144 client observations.
CPU assignment and process startup order varied together. The old/old
control always used server CPU 5 and the new/new control CPU 6, so the
controls measure positional variation and cannot compare build speeds.
Changes from the prior series include build paths, scheduling, sample
count and interleaving. These runs cannot attribute the earlier gap
to one cause.

To repeat, export the two archives from the repository root, then run
the scripts in a fresh disposable Linux directory containing the archives
and files in [affinity](affinity/). Make the pinned images available
first. The build downloads locked crates. The run needs CPUs 5 and 6.

```sh
git archive 2ba662ff Cargo.lock Cargo.toml src examples tests/fixtures > before.tar
git archive 5310def6 Cargo.lock Cargo.toml src examples tests/fixtures sdk/python scripts > after.tar
# In the disposable directory
sh build.sh
sh run.sh
python3 analyze.py
```

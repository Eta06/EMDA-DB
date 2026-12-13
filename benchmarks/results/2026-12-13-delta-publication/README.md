# Verifying an overlay before delta publication

The baseline is 0ce2c836. The candidate changes only publication replay in
`src/checkpoint_store/delta_store.rs`. Reopen still independently constructs
a map from log records for small runs and verifies larger runs via spill.
Every publication validates the record checksums and updates the prefix
hash. The run is still synchronized, reopened and compared before selection.

The candidate borrows the sorted keys and expected locations into one
vector. A four-byte prefix speeds comparisons, with a full key comparison
on ties. A flag per key tracks whether its most recent replayed operation
matches the expected location or tombstone. A key absent on either side
prevents publication. This avoids retaining a second tree of allocated
keys during staging.

## macOS arm64

The [previous trace](../2026-12-13-point-separators/timing) showed stalls
at two overlay boundaries. Eight separate baseline publications measured
median elapsed times of 3.14 ms for setup including prefix work, 3.59 ms
for replay and comparison, 4.39 ms for writing and syncing the run,
2.98 ms for directory synchronization, 0.017 ms for run open, 0.96 ms
for readback comparison and 11.58 ms for manifest publication. These
are separate medians. Stage instrumentation prints to stderr and adds
overhead. Synchronization costs dominate, so the experiment targets
memory and CPU without removing flushes.

Each comparison used 12 ABBA cycles with 24 processes per arm. The
trial timer covers only `publish_delta()`. CPU and peak RSS from wait4
cover the process including open, publication, independent reopen and
16,384 exact position checks. CPU includes user and system time.
The probe uses a fresh clone of the same closed fixture at the original
absolute directory path. File cache residency was uncontrolled.

| Metric | Baseline | Candidate |
|---|---:|---:|
| Median publication, ms | 24.626 | 23.842 |
| p95 publication, ms | 25.690 | 26.421 |
| Longest publication, ms | 29.615 | 36.350 |
| Median peak RSS, KiB | 5,880 | 5,424 |
| Median process CPU, ms | 82.958 | 80.896 |

The candidate averaged less CPU and peak RSS within each of 12 cycles.
Its mean publication time was lower in 9 cycles. The higher p95 and
maximum merit further measurement. These data do not establish a tail
latency improvement or explain earlier one-second write stalls.

Two earlier series used the same setup. A borrowed vector with full key
comparisons (`vec.jsonl`) saved 464 KiB at median peak RSS but raised
median publication time from 24.148 to 24.928 ms. A borrowed hash table
(`hash.jsonl`) reduced median publication from 25.967 to 22.189 ms while
raising median peak RSS by 304 KiB. Only the prefix vector was retained.
The two discarded variants have raw timing records only.

## Linux x86-64 with a 64 MiB ceiling

On Atlas, each process ran in a fresh cgroup with two CPUs, no swap and
no network. The same two binaries ran 12 ABBA cycles per workload. Setup
used a disposable baseline store per workload. The permuted workload used
the Mac key schedule. The shared workload inserted 16,384 distinct new
keys with an eight-byte `tenantA/` prefix and a permuted suffix. All four
routing bytes tie in this workload. Its mix differs from the permuted one,
so compare builds within a workload. Each trial copied the closed store
before opening it. No global cache eviction was performed.

| Workload | Metric | Baseline | Candidate |
|---|---|---:|---:|
| Permuted | Median publication, ms | 43.664 | 32.147 |
| Permuted | p95 publication, ms | 53.112 | 40.956 |
| Permuted | Maximum publication, ms | 53.324 | 44.300 |
| Permuted | Median cgroup CPU, ms | 371.759 | 359.331 |
| Permuted | Median cgroup peak, bytes | 7,958,528 | 8,005,632 |
| Shared | Median publication, ms | 41.240 | 38.002 |
| Shared | p95 publication, ms | 53.441 | 46.230 |
| Shared | Maximum publication, ms | 59.519 | 49.340 |
| Shared | Median cgroup CPU, ms | 367.547 | 361.734 |
| Shared | Median cgroup peak, bytes | 8,077,312 | 7,995,392 |

Median publication time fell 26.4% and 7.9% respectively. Within-cycle
means favored the candidate in 12 and 11 cycles. With 24 samples per arm,
nearest-rank p95 is the second largest observation. CPU includes setup
inside each trial container and verification. Cgroup peaks include file
cache and showed no consistent reduction. All 96 trials passed their
reopen checks with no OOM. The first setup attempt produced no trials
because the collector expected output from a silent setup command.
The corrected collector ran the full series on new stores.

These results measure explicit publication on this host. They do not
predict overall write throughput, service latency or concurrent behavior.

## Recovery and test boundaries

On the Mac, 415 checkpoint store library tests passed with server and
packed SQL enabled. The [additional corruption test](../../../src/checkpoint_store/delta_store/tests.rs)
also passed independently. It damages a superseded record, checks refusal
before staging, corrects the test byte and confirms that 256 maximum-length
keys with the same first 1,022 bytes survive publication and reopen.
The separate mismatch test exercises missing and extra tombstones, a stale
location with identical bytes, repeated operations and a key-count limit.

The process interruption test in [checkpoint_delta_kill.rs](../../../tests/checkpoint_delta_kill.rs)
failed its progress assertion when run concurrently with the library suite.
It reached 54,650 recovered keys in 80 rounds. The same binary run alone
reached 121,000 in 24 rounds and passed. See the round summaries for the
[concurrent](kill-concurrent.log) and [isolated](kill-isolated.log) runs.
Each successful round checks the complete store against the acknowledged
prefix and allows at most one additional whole batch. The checks found no
state mismatch. The concurrent run did not cover the target size. The
test thresholds are unchanged. Neither test simulates physical power loss.


## Reproduction

Use private disposable build directories. The measurement used Rust
1.100.0, locked dependencies and release builds with incremental
compilation off. The million-key scan benchmark is not needed here.
The baseline example prepares 100,000 permuted 16-byte keys with
64-byte values and reclaims the store. The probe adds 16,384 changes
with every fifth key deleted, leaving the overlay pending at close.
Every timed child opens this store, explicitly publishes the overlay,
closes, reopens and checks the changed keys and values. There is no
concurrent client or maintenance worker. The timer excludes the next
write, and reopening can have different prefix state than a continuing
writer. This is a publication microbenchmark.

For macOS, copy probe.rs to examples/ in each source export. Build
with `cargo build --locked --offline --release --example probe -j4`
and copy the executables as base and new into a fresh scratch directory.
Also build the baseline economy_index_bench as prepare. For trace, run
trace.py at the root of a separate baseline export before building probe.
Copy run.py to scratch and run there on APFS with Python 3.15.

```sh
set -e
mkdir fixture
./prepare economy-point fixture 100000 prepare
./prepare economy-point fixture 100000 reclaim
./base fixture/store setup
mv fixture backup
python3.15 run.py trace > stages.jsonl
python3.15 run.py > abba.jsonl
```

The archived driver creates and removes its own fixture per trial and
refuses an existing fixture directory. The original driver replaced the
prior trial's copy at the start of the next trial. Both clone the same
backup before launching the probe.

For Linux, export baseline Cargo.toml, Cargo.lock, src, examples and
tests/fixtures into an empty directory. Copy the candidate delta_store.rs
to its root as candidate.rs, along with probe.rs, linux-probe.py, build.sh
and linux.py. With Docker and the pinned images cached, run

```sh
set -e
python3 linux-probe.py
sh build.sh
python3 linux.py > linux.jsonl
```

Run `python3 analyze.py` in the archived results directory. It checks
build consistency, trial order and the Linux memory limits before
summarizing. The probe only completes successfully after all expected
values and absences match on reopen.

# Concurrent SQL reads under a Linux server limit

## Results

The ordinary three-query CPU regression on macOS also appeared on
Linux with fixed CPU placement. CPU per attempt increased in both
orders (+3.57% and +0.53%). The largest repeatable adverse result was
economy with mixed permissions on pinned CPUs. Throughput fell 6.70%
and 2.85% in the separate orders. The worst authorized reader's p99
rose 12.22% and 7.57%. Default placement reversed both trends in
both orders. These results do not support a general speedup claim.

| Placement | Profile | Schedule | Reads/s change | CPU change | Worst p99 change | CPU wins |
|---|---|---|---:|---:|---:|---:|
| Pinned | Ordinary | Two | +1.88% | +0.41% | +1.51% | 7/16 |
| Pinned | Ordinary | Three | −1.57% | +2.24% | +0.86% | 5/16 |
| Pinned | Ordinary | Mixed | −0.38% | −1.52% | −0.22% | 8/16 |
| Pinned | Economy | Two | +1.64% | +0.72% | −3.13% | 9/16 |
| Pinned | Economy | Three | −0.28% | +2.06% | −0.81% | 7/16 |
| Pinned | Economy | Mixed | −4.21% | +6.35% | +9.80% | 3/16 |
| Default | Ordinary | Two | +3.13% | −1.19% | −1.40% | 10/16 |
| Default | Ordinary | Three | −2.27% | +0.11% | −3.31% | 5/16 |
| Default | Ordinary | Mixed | +0.83% | −1.92% | +6.03% | 12/16 |
| Default | Economy | Two | +0.58% | −2.05% | −3.92% | 9/16 |
| Default | Economy | Three | +4.82% | −1.67% | −3.59% | 12/16 |
| Default | Economy | Mixed | +1.90% | −2.70% | −13.34% | 9/16 |

All 4,718,592 timed outcomes matched across 64 trials, including
393,216 filtered empty results and 393,216 table denials. No OOM
events occurred. Maximum server peak was 10,366,976 bytes.
The driver fails on unexpected errors and never retries measured reads.
No cache hit counts or lock wait times were collected. In particular,
the pooled default ordinary three-query throughput fell even though
the separate medians increased in both orders. Prefer examining each
order and the pair counts before interpreting small differences.

## Method

Compared the FIFO cache at 78fb219a with second chances and deferred
allocation at 5af18c05. Both builds print 0.9.0. The executable hashes
in the reports distinguish them. Neither is the published 0.9.0 package.
This measures the net change across both patches.

Atlas ran a fresh server per trial with a two-CPU quota, 64 MiB,
no swap, MALLOC_ARENA_MAX=2 and disk-backed scratch. The four
Python readers shared the server's loopback network in a separate
client container. Both containers used the same pinned Python image.
The client read only the server's cpu.stat through a read-only bind
mount. Each timed interval was measured across barriers using
usage_usec. The driver checked the cgroup identity, limits, CPU
intervals, peak, OOM counts and exit status. The memory peak spans
both profiles and includes startup. A cap alone does not establish
memory pressure.

The [workload](../README.md) runs ordinary then economy in one server
process with two distinct projects. Each cell uses four TLS sessions
with 48 warmups and 3,072 measured operations per session. These
128-row hot point reads exclude disk-heavy queries, concurrent writes
and cold wakes. Mixed throughput excludes expected table denials.
CPU per attempt includes them. Each p99 observation is the worst
authorized lane's nearest-rank p99. The host also runs other services.

The order was pinned, default, reverse-default, reverse-pinned.
Pinned requests CPUs 4–5 for the server and 0–3 for the clients.
Default leaves placement to Linux. Each file has four ABBA cycles.
Reverse files swap binary arguments. Pooling by executable digest
gives 16 trials of each server per placement. Paired wins compare
adjacent trials, while percentage changes compare medians.

## Reproduction

From the repository root on a disposable Linux host with Docker,
cgroup v2, eight CPUs numbered 0–7, Python 3.13 and OpenSSL, use a
private disk-backed working directory. The Rust and Python images
referenced in build.sh and docker_lab.py must already be present.
The build needs access to locked crates. No service ports are exposed.

```sh
out=benchmarks/results/2026-12-13-sql-scope-load/linux
work=$(mktemp -d /var/tmp/sql-scope.XXXXXXXX)
mkdir "$work/baseline" "$work/candidate"
git archive 78fb219a Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$work/baseline"
git archive 5af18c05 Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$work/candidate"
git archive HEAD scripts sdk/python | tar xf - -C "$work/candidate/"
cp "$out/"*.sh "$work/"
(cd "$work" && sh build.sh && sh run.sh && sh reverse.sh)
python3 -B "$out/compare.py"
```

The final command checks the archived reports. To check fresh reports,
append `--reports "$work" --hashes OLD NEW` with the two SHA-256
digests printed by build.sh in order. Remove the private working
directory after inspecting the results.

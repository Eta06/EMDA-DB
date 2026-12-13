# Explicit atomic inserts on Linux

All 245,760 inserts matched after clean reopen across 120 trials.
With four writers the existing economy point API delivered 2,455 keys/s
versus 1,067 for direct put, with p99 down from 7.64 to 2.63 ms.
It won on both measures in all six paired rounds, with 898 median commits
per 2,048 writes. A single writer still needed 2,048 commits and had
lower median throughput on the point API. The server already takes this
path, so this comparison establishes no new server speedup.

When all keys can commit together, four writers inserting 32 keys per
request reached 67,776 keys/s on ordinary (emda), 30,434 on economy and
21,430 on SQLite. SQLite led single-writer single inserts at 1,613 keys/s.
At four writers its single-insert median trial maximum exceeded a second
even though p99 was below 2 ms. These are short, cached embedded insert
trials on one shared host. Do not extrapolate to mixed client traffic
or treat a batch as separately acknowledged writes. No changes to write
policy, durability or the public protocol follow from this run.

## Method

The [table](table.md) reports independent medians of six process results
per cell, including the median of each process's maximum commit latency.
Each trial uses a new database and 2,048 distinct, ordered 8-byte keys
with 64-byte values. Writers start together on disjoint contiguous ranges.
The three base engines occupy each relative position twice across six
permutations. In single-key cells, economy-point runs adjacent to economy,
alternating which goes first. Cells rotate between rounds.
Payload generation counts toward wall throughput. Latency measures the
whole write request including any lock wait. Percentiles use nearest rank
across all writers in each trial. The 32-key trials have just 64 requests,
so their p99 is the maximum. Peak is process VmHWM before closing the
writer, including the driver. Reopen excludes the subsequent ordered
byte comparison. Neither open nor close counts toward write throughput.

Single inserts use put or autocommit except for economy-point. That
arm invokes the server's write_point_detailed_until with a fresh 15 s
deadline per call, directly on the embedded store. The second table
counts group synchronizations plus fallback single commits from engine
counters and compares adjacent economy-point and economy results. Larger requests use a single
write_batch or BEGIN IMMEDIATE and COMMIT. SQLite 3.54.1 uses WITHOUT
ROWID, a 15 s busy timeout and WAL with synchronous FULL checked on
each writer connection. Ordinary uses Store::open. Economy uses a managed
delta store, group commit enabled, maintenance worker,
4 GiB quota and reclaim reserve with fold bound and lookup enabled.
CheckpointStore::put and write_batch both take the exclusive writer
path. The group commit setting applies only to the point API. This test
does not exercise quota pressure, overwrites, power loss, server admission
or TLS. No memory cap was imposed. These tiny databases fit in cache.

## Reproduction

Atlas x86-64, Debian 13.8, Linux 6.12.118, ext4 under /var/tmp.
Engine source f86f2ccd with the benchmark from this change
(SHA-256 0b6c049b991b051ba6f329c1772e5de88b535d7918426a372dd99cacabca5b57).
Rust 1.100.0, release executable SHA-256
7156a1ac13d584a9411641739a877c69bc5b31887e24185c4d11be3b36c40754.
Use a fresh disposable checkout on disk with Docker and Python 3.13.
The build runs in a container, the benchmark directly on Linux.

```sh
set -eu
out=benchmarks/results/2026-12-13-atomic-writes
docker run --rm -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo \
  rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 \
  cargo build --locked --release --example durable_kv_write_bench
mkdir replay
cp "$out/run.py" "$out/review.py" replay/
python3 replay/run.py > replay/runs.jsonl
gzip -n replay/runs.jsonl
python3 -B replay/review.py
```

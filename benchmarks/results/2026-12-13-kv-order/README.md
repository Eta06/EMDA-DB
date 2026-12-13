# Single-client durable KV with balanced launch order

[Results and resource costs](summary.md) cover 36,000 timed calls with
zero reported mismatches or cgroup OOM events. Economy led Redis in four
of six groups but had a slightly lower median rate (1,368 vs 1,380 ops/s).
Their ranges overlap. Neither has a reliable lead here. Both EMDA profiles
trailed PostgreSQL and SQLite in every group.

Economy GET p50 was 137 µs versus 168 µs for PostgreSQL, but overwrite
p50 was 1,048 versus 547 µs. With 618 writes per 1,000 calls, durable
write latency remains the main performance target. Economy used 0.55 CPU
seconds and wrote 3.50 MiB per launch at the median versus PostgreSQL's
0.99 seconds and 7.57 MiB. These are resource measurements on one host,
not a price or a guarantee for other workloads.

## Scope

This repeats the [installed package comparison](../2026-12-13-installed-kv/)
on Atlas Linux x86-64, using its unsigned c07758c6 package. The harness
and Python SDK came from 89c0527d. The server SHA-256 was
`fa9b728bb9b28f228c15f32c3913d9132743b86c696f7c0e4b5b0118819f6498`.
This is a development measurement. Repeat on the final candidate.

Each row of the [driver](run.sh) schedules six deployments in sequence.
Each deployment occupies every position once, and each ordered pair of
different deployments occurs once as immediate neighbours **within** a row.
The [launch log](order.log) records the order. Row boundaries, other host
activity and longer-lived cache effects remain uncontrolled. All runs use
the same seed. A win counts a higher throughput in the same row, with no
adjustment for noise. Six rows cannot establish statistical significance.

Every launch starts with fresh storage, preloads 256 keys and measures
1,000 calls with one synchronous client and 64-byte values. There are
382 GETs, 198 inserts, 252 overwrites and 168 deletes. GETs and final
state are checked in every trial. SQLite also verifies after reopen.
SQLite WAL FULL is embedded. EMDA reuses hybrid TLS sessions. Redis
AOF always, PostgreSQL synchronous commit and MongoDB journaled writes
use plaintext loopback. Durability and transport contracts differ.

SQLite receives four CPUs and 1 GiB. The other deployments split that
allowance equally between driver and service. Swap is disabled. CPU and
block counters include setup inside the client run and verification.
Layered devices can count I/O twice. Peak memory includes file cache.
The lower and upper bounds use the larger and the sum of the cgroup
peaks, respectively. The table reports medians across six launches,
including medians of within-run percentiles. This small working set
does not test the 64 MiB memory limit or cold random reads.

## Replay

On a disposable Docker host, extract `scripts/benchmarks/kv_competitors`
and `sdk/python` from the harness revision into an empty workspace.
Copy the original package there as `candidate.tar.gz` and run
`sh run.sh` from that workspace. The archive hash is checked before
extraction. Use the repository checkout to verify the archived run below,
or pass the new absolute results directory to the reviewer instead.

```sh
out=benchmarks/results/2026-12-13-kv-order
(cd "$out" && shasum -a 256 -c SHA256SUMS)
python3 -B "$out/review.py" "$out" | diff -u "$out/summary.md" -
```

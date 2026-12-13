# Installed Linux package under two KV payload sizes

Writes remain the biggest gap to PostgreSQL. With four clients and
64-byte values, economy GET p50 was 181 µs against 262 µs for PostgreSQL.
Overwrite p50 was 1,672 µs against 812 µs. At 4 KiB the corresponding
GETs took 232 and 312 µs and overwrites took 1,939 and 980 µs.
Writes made up 2,477 of 4,000 operations in both four-client plans.
The separate [sync trace](../2026-12-13-tls-sync/) and
[gather experiment](../2026-12-13-tls-gather/) document why fewer syncs
alone do not guarantee better mixed-load tail latency.

## Median mixed operations per second

| Deployment | [64 B, one](c1/details.md) | [64 B, four](c4/details.md) | [4 KiB, one](large1/details.md) | [4 KiB, four](large4/details.md) |
|---|---:|---:|---:|---:|
| Ordinary | 1,299 | 2,900 | 1,022 | 3,068 |
| Economy | 1,503 | 3,550 | 1,082 | 3,029 |
| Redis | 1,129 | 2,333 | 1,396 | 2,118 |
| PostgreSQL | 2,137 | 6,110 | 1,949 | 5,159 |
| MongoDB | 1,182 | 2,567 | 609 | 2,163 |
| SQLite | 2,561 | 3,713 | 3,237 | 3,322 |

SQLite led both single-client trials. With four clients its p99 stayed
below 1 ms but individual overwrites took over 830 ms. At 4 KiB and
four clients, economy used 7.92 CPU seconds and wrote 55.56 MiB versus
9.15 seconds and 197.33 MiB for PostgreSQL. Their peak memory bounds
were 38.75–69.15 and 226.33–266.91 MiB respectively. The reported
block reads rounded to zero throughout the main sweep. This small
working set gives no evidence for cold random reads.

## Empty storage and order control

The [separate control](fresh/details.md) reversed the one-client 64 B
deployment order. Economy moved from 1,503 to 1,004 ops/s while Redis
moved from 1,129 to 1,434. The relative ranking reversed. Workload
timing finishes before startup sampling. Changing the startup directory
cannot account for this swing within a trial. Keep the runs separate.

Use only the [fresh startup samples](startup.md) for cross-service
comparisons. In c1 EMDA reopened data while other services started
empty. In fresh each service started empty three times. After five
idle seconds, median server cgroup charges including file cache were
0.95 MiB ordinary, 1.12 economy, 10.42 Redis, 73.37 PostgreSQL and
113.08 MongoDB. TCP and first query are cumulative from Docker start,
including probe containers and polling. The queries were project status,
PING, SELECT 1 and MongoDB ping. SQLite has no separate service. These
times exclude Harbor and cannot predict wake time for populated projects.

Across the two sweeps all 198,000 timed operations passed read and
final-state verification without a reported cgroup OOM. SQLite reopened
its database for verification. Other engines checked live state.
For separate restart evidence see the [upgrade rehearsal](../2026-12-13-installed-upgrade/).

## Method and replay

Atlas x86-64 ran the unsigned [c07758c6 Linux package](../2026-12-13-installed-upgrade/BUILD-INFO.json).
The server SHA-256 was
`fa9b728bb9b28f228c15f32c3913d9132743b86c696f7c0e4b5b0118819f6498`.
Each deployment had four CPUs and 1 GiB total, no swap. Embedded
SQLite WAL FULL had the whole allowance. The others split it equally
between server and client. Economy had two malloc arenas. These numbers
do not qualify a 64 MiB worker. EMDA reused hybrid TLS sessions. Redis
AOF always, PostgreSQL synchronous commit and MongoDB journaled writes
ran on plaintext loopback. Driver costs, transports and persistence
contracts differ.

Each client preloaded 256 keys and ran 1,000 mixed operations per round.
Each cell used three rounds with seed 20261212. Throughput and p99 are
medians across rounds. Per-operation tables also report the worst sample.
Cgroup CPU and block I/O include preload, verification and driver costs.
Layered devices may count I/O twice. Peak bounds include file cache and
use independent cgroup peaks. Short trials on one host cannot establish
stable rankings or cost per tenant.

To rerun on a disposable Linux host with Docker, export
`scripts/benchmarks/kv_competitors` and `sdk/python` at `c07758c6`
into an empty directory. Put the retained archive at `candidate.tar.gz`
and copy both shell drivers there. Export the same source paths from
`258c8c60` into the subdirectory `fresh/`. Run the following in order.

```sh
sh run.sh
sh fresh.sh
mv fresh-results results/fresh
```

From the repository root, validate this archive or substitute the absolute
path to the new results directory for the last argument.

```sh
out=benchmarks/results/2026-12-13-installed-kv
sh "$out/review.sh" "$out"
```

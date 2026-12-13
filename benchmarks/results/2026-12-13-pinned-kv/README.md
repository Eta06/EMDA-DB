# Durable KV on the pinned Linux development build

**Prioritize durable writes.** At four clients, economy spent 93.3% of
summed client call time in writes at 64 B and 92.2% at 4 KiB. This places
an upper bound on how much faster reads alone can make the mixed workload.
The [sync trace](../2026-12-13-tls-sync/) measured about two writes per
sync with four writers. Keep the current acknowledgement order and full
sync. The [longer gather window](../2026-12-13-tls-gather/) increased
economy p99 by 47.8% in a longer PUT run. Reject that tradeoff.

| Four clients | Ordinary | Economy | Redis | PostgreSQL | MongoDB | SQLite |
|---|---:|---:|---:|---:|---:|---:|
| 64 B median ops/s | 2,994 | 3,081 | 2,272 | 5,486 | 2,677 | 3,635 |
| 4 KiB median ops/s | 2,898 | 2,957 | 2,102 | 4,858 | 1,999 | 3,293 |

Economy finished ahead of Redis and MongoDB in all 12 four-client
comparisons against each. PostgreSQL led economy in all 12. At 4 KiB,
economy GET p50 was 246 µs versus PostgreSQL's 338 µs, but overwrite
p50 was 1,991 versus 1,042 µs. SQLite had a 917 µs median overall p99
and a worst call of 1.13 seconds. Economy's corresponding values were
3,123 µs and 10.5 ms.

With four clients at 4 KiB, economy used 3.40 CPU seconds versus 4.19
for PostgreSQL and 1.83 for SQLite. Block counters recorded 18.49 MiB
written versus 65.44 and 80.25 MiB. The economy median peak memory
bounds of 29.12–43.74 MiB sit below PostgreSQL's 131.03–171.48 MiB
and span SQLite's 42.01 MiB. These numbers include clients.

Single-client results varied by payload. At 64 B economy reached
1,446 ops/s versus 1,351 for Redis, winning four of six pairs. At 4 KiB
it reached 1,159 versus 1,363, winning one pair. Both EMDA profiles
trailed PostgreSQL and SQLite in all single-client groups.

All 144 launches together timed 360,000 calls including 137,160 GETs.
Inline reads and final live and deleted keys matched the reference
model with no reported cgroup OOM. SQLite also verified after reopening.
The service checks used live state. For restart checks on this package
see the [separate recovery rehearsal](../2026-12-13-pinned-linux/).

## Comparability

Atlas Linux x86-64 ran the unsigned [7d16ac5f package](../2026-12-13-pinned-linux/).
The package contains a post-0.9 server with the same binary digest as the
[earlier package](../2026-12-13-installed-upgrade/BUILD-INFO.json).
Its [fresh startup measurements](../2026-12-13-installed-kv/startup.md)
remain separate. Those samples used the same executable and identical
benchmark and Python SDK trees (258c8c60). Empty server cgroup charges
after five idle seconds were 0.95 MiB ordinary and 1.12 MiB economy.
These figures include file cache. They cannot predict the cost of
waking populated projects through Harbor.

Each deployment had four CPUs and 1 GiB in total with swap disabled.
SQLite WAL FULL ran embedded with the entire budget. Each service and
its load generator had two CPUs and 512 MiB each. EMDA used persistent
hybrid TLS sessions. Redis AOF always, PostgreSQL synchronous commit and
MongoDB journaled writes used plaintext loopback. Protocol, driver and
durability contracts differ. This test does not qualify 64 MiB operation.

The four schedules ran sequentially in the order 4×64 B, 1×4 KiB,
4×4 KiB, 1×64 B. Each schedule has six groups of six fresh deployments.
Every deployment occupied each position once and immediately followed
each other deployment once within a group. The same seed (20261212)
produced the same requests within a schedule. Every client preloaded
256 keys then issued 1,000 synchronous operations on its own keys.
Increasing concurrency increases total work and data size. The run does
not isolate scaling or model contention on a shared hot key.

The [tables](summary.md) report medians across six launches except for
throughput ranges, paired wins and worst calls. For each launch, multiply
each operation count by its mean latency. The write share divides the
sum for inserts, overwrites and deletes by the sum for all operations.
Calls can overlap. This measures client time and cannot attribute it
to an individual syscall. High maxima can coexist with low p99 values.

CPU and block I/O include driver, preload and verification costs. Layered
devices can double-count I/O. Memory bounds use the larger and the sum
of two independent cgroup high-water marks, including file cache. Six
repetitions on a shared host do not establish a stable ranking or prices.

## Replay

Run the following from this directory with the repository checkout present.

```sh
python3 -B review.py | diff -u summary.md -
```

To repeat on a disposable Linux host with Docker, export
`scripts/benchmarks/kv_competitors` and `sdk/python` from 7d16ac5f into
a new private directory. Copy [run.sh](run.sh) and the matching archive
as `candidate.tar.gz`. Execute `sh run.sh` from that directory.
Place a copy of review.py next to the four resulting directories under
benchmarks/results in the checkout. Keep a new run separate from this
record. For a different package update the expected archive and executable
digests and identify the build before interpreting any results.

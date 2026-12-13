# Mixed KV and idle cost of the Linux development package

Atlas x86-64 ran the [unsigned b8d2927c package](../2026-12-13-linux-route-cost/BUILD-INFO.json)
with the driver from `926da9b7`. Its emda-server SHA-256 is
`f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a`.
The printed 0.9.0 version is ambiguous. See [package pins](../2026-12-13-package-skew/pins).

## Findings

All 90,000 timed operations passed inline read and final-state checks
with no cgroup OOM event. The harness also reopened SQLite for verification.
The other engines verified live state. See the separate [EMDA recovery
rehearsal](../2026-12-13-package-skew/) for restart behavior.

| Profile | 1 client ops/s | 4 clients ops/s | 4 clients GET p50 µs | 4 clients overwrite p50 µs |
|---|---:|---:|---:|---:|
| Ordinary | 1,371 | 2,881 | 203 | 2,057 |
| Economy | 1,464 | 3,231 | 195 | 1,855 |
| PostgreSQL | 2,552 | 5,353 | 296 | 915 |

At four clients economy exceeded Redis (2,309), MongoDB (2,722)
and embedded SQLite (3,055) in mixed throughput. At one client SQLite
reached 2,394. PostgreSQL led both mixes. Writes accounted for 2,477
of 4,000 operations per four-client round. All three PostgreSQL write
medians fell below 0.92 ms while both EMDA profiles exceeded 1.83 ms.
This makes durable writes the next target. A [prior gathering experiment](../2026-12-13-tls-gather/)
raised economy tail latency, so these results alone do not justify
changing group timing or sync policy.

[Idle samples](startup.md) are medians of three new containers per service
after the one-client run. After a five-second idle window, server cgroup
charges were 1.07 MiB ordinary and 1.32 MiB economy, including file cache.
EMDA reopened the preceding test directory while other services started
fresh. The cumulative TCP and first-query probes include Docker startup,
client container launches and polling. The queries were EMDA project
status, PostgreSQL SELECT 1 and Redis or MongoDB ping. SQLite has no
separate server. These probes exclude Harbor orchestration and do not
measure cold storage wake or per-tenant marginal RAM.

## Scope

The [one-client](c1/details.md) and [four-client](c4/details.md) plans
match the [earlier equal-budget comparison](../2026-12-13-equal-budget-kv/).
Three rounds each used 256 preloads and 1,000 timed operations per client,
with 64-byte values. Each engine ran in isolation from the other five
on a shared VM. Four clients ran first, then one in reverse engine order.
Host load, filesystem activity and run order can move the results. This
is a small working set and does not establish a regression or improvement
against a different build.

Four CPUs and 1 GiB total including the driver, swap disabled. SQLite
used the whole allowance in one process. Other deployments split it
equally between server and driver. EMDA used persistent hybrid TLS,
Redis AOF always, PostgreSQL synchronous commit and MongoDB journaled
writes used plaintext loopback, and embedded SQLite used WAL FULL.
Durability contracts, client implementations and transports differ.
Economy used two malloc arenas and the same server budget as ordinary.
This run does not qualify the separate 64 MiB deployment.

The first table per plan shows medians across rounds including the
median of round maxima. The second reports the largest observed latency
per operation across all rounds. CPU and block I/O include preload,
validation and driver work. Layered devices may double count bytes.
Memory bounds use independent cgroup peaks including file cache.
They cannot establish the cost of hosting many idle tenants.

## Replay

From a clean disposable Linux export of scripts and sdk/python at
`926da9b7`, put the retained package at candidate.tar.gz and run
`sh run.sh` with Docker and driver download access. Use the script
in this directory. The archive digest is checked before extraction.
To validate the published data and regenerate the detailed tables,
run from this repository root with the reporter from `dc465790` or later

```sh
out=benchmarks/results/2026-12-13-package-kv
sh "$out/review.sh" "$out"
```

For a fresh run pass the new results directory instead. The report
requires identical workload metadata across all six deployments per
client count and checks each category against the overall timings.

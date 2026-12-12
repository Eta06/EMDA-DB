# Small mixed KV workload on Atlas Linux

Diagnostic only. At eight clients both EMDA profiles completed more operations
per second than Redis, MongoDB and SQLite in this run. PostgreSQL led at both
concurrency levels. SQLite had lower p99 at eight clients. The trials are too
short and the transports too different for a general ranking.

EMDA was built at 2db2e558 with Rust 1.100 in rust:1-bookworm using
`cargo build --locked --release --features server,packed-sql --bin emda-server`.
The binary digest is in each EMDA file. Its version string was still 0.6.1.
The placeholder engine_version in these files does not identify a release.
The SDK and server came from the same pre-0.7 source.

Each cell uses three consecutive rounds against a fresh server for each
engine and client count. Each round uses a new namespace. The previous
round's data remains in place. Each client preloads 50 keys then runs 400
operations, with 64-byte values and a deterministic key stream partitioned
per client. The weights are 40% get, 20% insert, 25% overwrite, 15% delete.
The measured windows exclude preload and final verification. The table
reports medians of round throughput and round latency percentiles.

| Engine | Clients | ops/s | p50 ms | p99 ms | Peak MiB |
|---|---:|---:|---:|---:|---:|
| [ordinary](ordinary-1.json) | 1 | 1360 | 0.93 | 1.48 | 9.2 |
| [economy](economy-1.json) | 1 | 1299 | 1.00 | 1.88 | 7.2 |
| [sqlite](sqlite-1.json) | 1 | 1710 | 0.79 | 1.36 | 20.2 |
| [redis](redis-1.json) | 1 | 1278 | 0.98 | 1.71 | 11.6 |
| [postgres](postgres-1.json) | 1 | 2301 | 0.51 | 0.77 | 90.0 |
| [mongodb](mongodb-1.json) | 1 | 1164 | 0.84 | 2.15 | 145.6 |
| [ordinary](ordinary-8.json) | 8 | 4979 | 1.83 | 3.56 | 7.4 |
| [economy](economy-8.json) | 8 | 5164 | 1.73 | 3.44 | 7.9 |
| [sqlite](sqlite-8.json) | 8 | 3295 | 0.31 | 1.44 | 25.1 |
| [redis](redis-8.json) | 8 | 3951 | 2.01 | 3.53 | 12.2 |
| [postgres](postgres-8.json) | 8 | 5904 | 1.24 | 3.24 | 90.2 |
| [mongodb](mongodb-8.json) | 8 | 2757 | 2.62 | 6.93 | 152.7 |

All 36 rounds matched the independent value model including deleted keys.
Each concurrency level used one workload digest across all engines. Only
SQLite was reopened for an integrity check. No fault injection was performed.

## Scope and cost

- Each server got two CPUs, a 512 MiB cgroup and no swap. Server peaks
  include startup, preload, validation and kernel cache. The Python driver
  ran separately. **SQLite shares the driver process**, so its peak includes
  Python, the workload and reference state. No SQLite memory advantage can
  be inferred either way. The JSON includes before and after CPU, I/O,
  memory and OOM counters over the broader run.
- EMDA uses persistent hybrid TLS sessions and durable commits. Economy
  sets MALLOC_ARENA_MAX=2. PostgreSQL 18.7 uses synchronous commit, Redis
  8.12 uses AOF always, MongoDB 8.0.40 requests journaled writes. All three
  use loopback TCP. SQLite 3.46.1 uses WAL FULL. Driver overhead, flush
  policies and data representations differ.
- No cache eviction. The datasets are small and the host is shared. The
  fixed engine order, Python scheduling and WAL checkpoints can affect
  results. This is independent of the million-key 64 MiB scan study.

## Reproduce

Run from a disposable, private Linux checkout with Docker and OpenSSL.
The driver uses images pinned by digest, an isolated network namespace
and no published ports. Create a fresh drivers directory and build the
binary as above. Keep each redirected file in a new output directory.

```sh
drivers=$(mktemp -d)
docker run --rm -v "$drivers:/drivers" python:3.15-slim-trixie python -m pip install --target /drivers 'psycopg[binary]==3.3.7' redis==6.4.0 pymongo==4.15.5
out=$(mktemp -d)
for n in 1 8; do
  for e in ordinary economy sqlite redis postgres mongodb; do
    python3 scripts/benchmarks/kv_competitors/docker_lab.py "$e" --binary target/release/emda-server --drivers "$drivers" --clients "$n" --ops 400 --rounds 3 > "$out/$e-$n.json" || exit 1
  done
done
```

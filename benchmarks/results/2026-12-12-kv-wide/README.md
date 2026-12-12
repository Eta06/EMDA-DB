# Large mixed KV workload on Atlas Linux

One timed round per invocation. Each of eight clients preloaded 25,000 keys with
1,024-byte binary values. The initial payload was 195.31 MiB. Each client
then issued 16,000 timed operations in a disjoint partition. Reads and
overwrites targeted the first tenth of live slots 90% of the time. Deletes
sampled all live slots uniformly and replaced a removed slot with the last
key. There was no cross-client write contention on a single key.

The workload digest was
`20fb2345b2dd0bc42b157bd90f2680fdc0000c1da104820342a7c2baa60a29f5`.
Every run must verify 40,702 read hits and 10,108 misses during the timed
phase, then check all 206,596 live values and 19,223 deletions. The writes
include 25,819 inserts and 32,148 overwrites. SQLite also closes and reopens
its database for a second verification. No silent retries are permitted.

## Initial ordinary refusal

The [first ordinary trial](ordinary-initial-error.json) returned `limit`.
The server then allowed at most 8 MiB of live key bytes in each store.
Each ordinary key uses 44 bytes including the K namespace byte,
`kvbench_disposable_trial_r0:` and the 15-byte logical key. The limit
allows 190,650 such keys. Even the preload requires 8,800,000 bytes.
The failure response does not include a count. No timing is reported for
the partial workload. There were no automatic retries.

The [original economy result](economy-initial.json) used the first server
binary and passed all checks. Both profiles are rerun after adding the
ordinary byte setting. The ordinary project explicitly requests 16 MiB
of key space. Existing projects retain the default 8 MiB limit.

## Reading the results

Latency and throughput cover the mixed phase. CPU and block I/O cover the
entire workload from driver start through final checks, including initial
data generation and writes. Server startup is excluded from CPU and I/O.
Cgroup peak includes file cache and startup. Each container had two CPUs
and 512 MiB without swap. SQLite ran inside the driver. For other engines
the larger individual peak and the sum bound the simultaneous total.
Block I/O counters may miss later writeback. No system cache flush was used.

This is a shared host. The fixed order, warm data, different transports
and one trial per profile limit conclusions. EMDA used persistent hybrid
TLS sessions. The other network servers used loopback TCP in an isolated
network namespace. SQLite used WAL FULL, PostgreSQL synchronous commit,
Redis AOF always and MongoDB journaled writes. These are distinct durability
contracts. This trial does not test power loss or equalize network overhead.

## Mixed phase and resource costs

| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak bounds MiB | Read MiB | Written MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 4877 | 1.962 | 4.099 | 12.73 | 199.50 | 309.55–486.35 | 0.00 | 546.16 |
| economy | 4486 | 1.932 | 5.018 | 56.24 | 226.98 | 299.71–476.45 | 0.00 | 601.86 |
| redis | 3796 | 2.035 | 4.580 | 33.88 | 166.97 | 421.76–606.93 | 0.00 | 990.22 |
| postgres | 4589 | 1.278 | 3.917 | 412.21 | 223.65 | 512.00–698.04 | 218.53 | 2855.04 |
| mongodb | 1340 | 3.181 | 53.073 | 298.43 | 445.98 | 512.00–699.88 | 618.51 | 2281.65 |
| sqlite | 3929 | 0.314 | 0.803 | 4735.54 | 92.80 | 498.15 | 0.00 | 4634.21 |

The table above includes the client. The table below excludes the client
for server-based engines. Both SQLite rows include the embedded driver.

| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak MiB | Read MiB | Written MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 4877 | 1.962 | 4.099 | 12.73 | 49.69 | 309.55 | 0.00 | 546.16 |
| economy | 4486 | 1.932 | 5.018 | 56.24 | 62.03 | 299.71 | 0.00 | 601.86 |
| redis | 3796 | 2.035 | 4.580 | 33.88 | 26.87 | 421.76 | 0.00 | 990.22 |
| postgres | 4589 | 1.278 | 3.917 | 412.21 | 72.83 | 512.00 | 218.53 | 2855.04 |
| mongodb | 1340 | 3.181 | 53.073 | 298.43 | 162.71 | 512.00 | 618.51 | 2281.65 |
| sqlite | 3929 | 0.314 | 0.803 | 4735.54 | 92.80 | 498.15 | 0.00 | 4634.21 |

### Per-operation p50 / p99 in milliseconds

| Profile | Read hit | Read miss | Insert | Overwrite | Delete |
|---|---:|---:|---:|---:|---:|
| [ordinary](ordinary.json) | 0.369 / 1.294 | 0.337 / 1.281 | 2.377 / 4.648 | 2.372 / 4.621 | 2.319 / 4.445 |
| [economy](economy.json) | 0.453 / 1.865 | 0.420 / 1.789 | 2.407 / 5.533 | 2.414 / 5.487 | 2.385 / 5.799 |
| [redis](redis.json) | 1.994 / 4.536 | 1.998 / 4.483 | 2.073 / 4.735 | 2.072 / 4.586 | 2.021 / 4.593 |
| [postgres](postgres.json) | 0.914 / 2.938 | 0.880 / 2.776 | 1.426 / 4.366 | 1.453 / 4.698 | 1.519 / 6.845 |
| [mongodb](mongodb.json) | 2.333 / 7.537 | 2.309 / 7.616 | 3.762 / 59.873 | 3.771 / 61.508 | 3.578 / 58.244 |
| [sqlite](sqlite.json) | 0.022 / 0.069 | 0.014 / 0.051 | 0.367 / 1.805 | 0.356 / 1.364 | 0.367 / 1.588 |

All six profiles completed 128,000 timed operations and the same final
checks with zero mismatches and no reported OOM events. Ordinary EMDA
had the highest throughput in this round. Its read-hit median was 369 µs
against 914 µs for PostgreSQL and 22 µs for embedded SQLite. SQLite had
the lowest median, p99 and combined CPU cost, with a maximum request
of 4.74 s. Both EMDA profiles wrote fewer block bytes than the other
profiles in this trial. The counters include preload and verification.

The earlier economy run reached 5,102 ops/s against 4,486 here. That
spread exceeds the 103 ops/s gap between PostgreSQL and economy in the
table. These runs used different builds at different times. They cannot
establish a regression or a stable performance ranking. This workload
does not measure a 64 MiB deployment or steady-state performance across
multiple reclamations.

## Reproduction

The initial order was economy, PostgreSQL, SQLite, ordinary, Redis and
MongoDB. The driver at `212b5ea8` used the server and SDK at `0971c663`.
The first binary predates the idle monitor shutdown fix. No project had
idle suspension enabled. The subsequent ordinary and economy runs use
`18879dc3`. To repeat the complete workload with the configurable budget,
use `18879dc3` for all six profiles.
The launchers, adapters and image digests are in the
[lab](../../../scripts/benchmarks/kv_competitors/docker_lab.py).
The build used Rust 1.100.0 on Linux x86-64, image
`rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
The two EMDA rows use SHA-256
`4c6f8b4c2c754cc2df5f08e4d2eb6ee1dd78711971c55680917962dbf3d4ede9`.
The initial executable SHA-256 was
`1ec5e775a0e9c428de3cb78caf39b5983f1c272df3d94b29cacab4d2081e7bba`.
The lab raises only EMDA project storage and key caps and extends the
preload barrier for all engines. Use a private disposable checkout.

```sh
set -eu
cargo build --release --locked --features server,packed-sql --bin emda-server
drivers=$(mktemp -d)
out=$(mktemp -d)
docker run --rm -v "$drivers:/drivers" \
  python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
  python -m pip install --target /drivers 'psycopg[binary]==3.3.7' \
  redis==6.4.0 pymongo==4.15.5 dnspython==2.9.2
for e in economy postgres sqlite ordinary redis mongodb; do
  python3 scripts/benchmarks/kv_competitors/docker_lab.py "$e" \
    --binary target/release/emda-server --drivers "$drivers" --clients 8 \
    --preload 25000 --ops 16000 --value-bytes 1024 --hot-set --large-fixture \
    >"$out/$e.json"
done
python3 -m scripts.benchmarks.kv_competitors.report "$out" --include-driver
python3 -m scripts.benchmarks.kv_competitors.report "$out"
```

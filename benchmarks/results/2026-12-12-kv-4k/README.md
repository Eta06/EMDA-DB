# Eight clients with 4 KiB binary values

Each run preloaded 16,384 keys (64 MiB of values), then executed the same
24,576 timed operations in eight disjoint client partitions. The hot set
skewed reads and overwrites. All runs checked 9,736 timed reads, including
1,962 misses. After 4,993 inserts, 6,170 overwrites and 3,677 deletes, each
engine had to return 17,700 live values byte for byte and confirm 3,677
absences. SQLite additionally reopened and checked integrity.

This is a warm, single-host comparison on shared Atlas Linux. No cache
flush, injected failures or conflicting writers. EMDA used hybrid TLS
sessions. Redis (AOF always), MongoDB (journaled) and PostgreSQL (synchronous
commit) used loopback TCP without TLS. SQLite used WAL FULL in the Python
driver. The [lab](../../../scripts/benchmarks/kv_competitors/docker_lab.py)
at 11d8f40c pins container images. The [driver setup](../2026-12-12-kv-mixed)
also installed dnspython 2.9.2.
EMDA server and Python SDK sources were 711a5095. The binary digest was
`138a8b56c49b018ec8d2b2b9fd06b98d9c4bd055cf3a2993ac4d038b8c882ad8`.

Each process group had two CPUs, 512 MiB and no swap. SQLite used one
group, each client/server pair two. Tables include driver CPU and block
traffic from setup to final checks. Timings cover the mixed phase only.
Peak memory includes file cache and workload generation. For separate
groups the peak lies between the higher individual peak and their sum.
These measurements cannot establish an engine-only RAM ranking. Zero block
reads can reflect the page cache. Late writeback may fall outside sampling.

## First order

Economy, PostgreSQL, SQLite, ordinary, MongoDB, Redis.

| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak bounds MiB | Read MiB | Written MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 4867 | 1.874 | 3.844 | 11.61 | 26.53 | 138.08–256.34 | 0.00 | 142.84 |
| economy | 4249 | 2.160 | 4.792 | 12.84 | 27.28 | 138.08–257.48 | 0.00 | 142.62 |
| redis | 3180 | 2.369 | 5.956 | 17.58 | 21.45 | 160.10–307.85 | 0.00 | 213.97 |
| postgres | 5028 | 1.431 | 4.205 | 34.94 | 31.91 | 503.13–651.69 | 0.00 | 587.68 |
| mongodb | 1401 | 3.120 | 82.298 | 255.61 | 50.93 | 460.38–611.25 | 0.00 | 492.15 |
| sqlite | 3848 | 0.318 | 0.868 | 3133.84 | 11.50 | 254.60 | 0.00 | 789.84 |

## Reverse order

Redis, MongoDB, ordinary, SQLite, PostgreSQL, economy.

| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak bounds MiB | Read MiB | Written MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 4486 | 2.077 | 4.461 | 10.95 | 26.68 | 137.89–256.21 | 0.00 | 141.88 |
| economy | 4288 | 2.152 | 4.684 | 10.65 | 27.73 | 137.96–257.39 | 0.00 | 142.53 |
| redis | 3767 | 2.049 | 4.574 | 13.60 | 21.86 | 160.32–308.32 | 0.00 | 213.79 |
| postgres | 3711 | 1.383 | 11.473 | 522.03 | 29.93 | 502.99–652.19 | 0.00 | 585.92 |
| mongodb | 1397 | 3.031 | 93.568 | 1794.70 | 49.53 | 459.04–610.05 | 0.00 | 499.86 |
| sqlite | 3851 | 0.314 | 0.909 | 3436.60 | 10.41 | 245.29 | 0.00 | 769.38 |

Both EMDA profiles completed more operations per second than SQLite,
Redis or MongoDB in each run. PostgreSQL changed rank between runs.
SQLite had much lower median and p99 latency but a maximum over three
seconds in both runs. These two trials cannot establish a general lead.
SQLite used less total CPU here. EMDA's combined memory bounds overlap
SQLite's peaks. The service-only peaks include cache and omit driver cost.

## Reproduction

Build with Rust 1.100.0 in rust:1-bookworm using
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
In the lab checkout with drivers installed as linked above, run the
following twice with fresh output paths, reversing the order for the
second pass. Raw JSON files are adjacent and under [reverse](reverse).
Four preliminary engine checks made during compilation are excluded.

```sh
out=$(mktemp -d)
for e in economy postgres sqlite ordinary mongodb redis; do
  python3 scripts/benchmarks/kv_competitors/docker_lab.py "$e" \
    --binary target/release/emda-server --drivers "$drivers" --clients 8 \
    --preload 2048 --ops 3072 --rounds 1 --value-bytes 4096 --hot-set >"$out/$e.json" || exit 1
done
python3 -m scripts.benchmarks.kv_competitors.report "$out" --include-driver
python3 -m scripts.benchmarks.kv_competitors.report "$out"
```

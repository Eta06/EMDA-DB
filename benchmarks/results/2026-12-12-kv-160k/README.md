# Eight clients with 40,000 preloaded keys

One run per profile, Atlas Linux, 2026-12-12. This extends the
[concentrated workload](../2026-12-12-kv-hot) to 160,000 timed operations
per profile. There were 63,767 reads, 32,190 inserts, 40,096 overwrites
and 23,947 deletes. The final pass checked 48,243 live keys and 23,947
deleted keys on each engine. Each client owns a separate key range.
The 64-byte values and popular keys favor cache hits. There was no
cache flush, competing updates to the same key or host restart.

## Results

| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak MiB | Read MiB | Written MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 4786 | 1.892 | 4.343 | 10.80 | 25.65 | 25.57 | 0.00 | 157.31 |
| economy | 4643 | 1.902 | 4.504 | 50.03 | 31.26 | 28.94 | 0.00 | 172.46 |
| redis | 3611 | 2.117 | 4.732 | 26.96 | 10.22 | 33.92 | 0.00 | 208.20 |
| postgres | 5491 | 1.357 | 3.590 | 28.66 | 36.71 | 156.50 | 0.00 | 660.55 |
| mongodb | 2382 | 3.018 | 8.999 | 35.06 | 78.13 | 215.80 | 0.00 | 483.00 |
| sqlite | 4033 | 0.316 | 0.715 | 9244.78 | 18.01 | 104.76 | 0.00 | 1670.88 |

Only the timed window contributes to operations per second and latency.
CPU, read and write totals also cover preload and final verification.
Peak memory is the cgroup high-water mark including file cache.
SQLite shares a process with the Python driver and workload generator.
The other measurements exclude client resources. The cgroups had a
512 MiB ceiling and two CPUs. This trial cannot establish a RAM advantage
over SQLite. Read and write counters cover block I/O attributed to each
group during sampling, excluding any later writeback.

EMDA used persistent hybrid TLS sessions. PostgreSQL, Redis and MongoDB
used unencrypted TCP inside an isolated network. SQLite used WAL FULL
in process. The [lab driver](../../../scripts/benchmarks/kv_competitors/docker_lab.py)
pins images. See the [original setup](../2026-12-12-kv-mixed) for driver
versions and durability modes. EMDA used 8f87622c with server and packed-sql,
still reporting 0.7.0. The binary SHA-256 is stored in both raw reports.
Each engine ran separately on the same shared machine, in fixed order.
The published Linux restore check overlapped part of MongoDB verification or execution. One sample per engine cannot establish a general ranking.

## Reproduction

Use the original Docker setup and build with the revision above.
Run from the repository root with the isolated driver folder in `drivers`.

```sh
out=$(mktemp -d)
for e in economy ordinary postgres redis sqlite mongodb; do
  python3 scripts/benchmarks/kv_competitors/docker_lab.py "$e" --binary target/release/emda-server --drivers "$drivers" --clients 8 --preload 5000 --ops 20000 --rounds 1 --hot-set > "$out/$e.json" || exit 1
done
python3 -m scripts.benchmarks.kv_competitors.report "$out"
```

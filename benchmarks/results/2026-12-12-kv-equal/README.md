# Mixed KV under equal aggregate limits on Atlas

The [published 0.9.0-alpha.1 Linux server](../2026-12-12-09-alpha)
and its SDK ran on December 12, 2026. The binary digest in each EMDA
record matches the signed package. Every deployment, including the
Python workload, was capped at four CPUs and 1,024 MiB without swap.
SQLite shared one container with its driver. Other engines used separate
two-CPU, 512 MiB containers and could not borrow spare capacity from
the other process. EMDA used persistent hybrid TLS. The other servers
used TCP on isolated loopback. SQLite ran in process. CPU, filesystem
caches, storage contention and transport overhead remain confounders.

Each client preloaded 1,000 keys and issued 2,000 mixed operations on
64-byte values in a disjoint partition. Each invocation used a fresh
server and three consecutive rounds with distinct namespaces. Each
round checked read hits, misses, surviving values and deletions against
the model. All 36 rounds passed. The 1-client workload verified 1,063
live keys and 321 deletions per round. With eight clients this grew to
8,785 live keys and 2,438 deletions. Counts exclude other namespaces.

The tables report medians of three round rates and latency statistics.
Max is the median round maximum. CPU and block I/O include client work,
preload and final verification across the three rounds. Server startup
is excluded from CPU and I/O. Peak includes file cache and startup.
Independent peaks bound combined memory. These figures cannot establish
database RSS. A single invocation per cell does not establish a ranking
across machines or workloads.

## One client

| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak bounds MiB | Read MiB | Written MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 1351 | 0.965 | 1.613 | 5.89 | 3.26 | 20.00–27.86 | 0.00 | 26.71 |
| economy | 1358 | 0.934 | 2.161 | 6.46 | 3.35 | 20.02–27.46 | 0.00 | 26.90 |
| redis | 1439 | 0.902 | 1.652 | 4.12 | 3.17 | 28.08–39.80 | 0.00 | 26.91 |
| postgres | 2109 | 0.548 | 1.011 | 3.12 | 3.98 | 91.14–121.26 | 0.00 | 54.92 |
| mongodb | 1163 | 0.898 | 2.174 | 4.54 | 8.81 | 146.61–176.27 | 0.00 | 26.75 |
| sqlite | 4206 | 0.306 | 0.581 | 2.43 | 0.94 | 22.96 | 0.00 | 76.65 |

## Eight clients

| Profile | ops/s | p50 ms | p99 ms | Max ms | CPU s | Peak bounds MiB | Read MiB | Written MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 5201 | 1.803 | 3.488 | 7.43 | 30.84 | 27.86–40.67 | 0.00 | 60.85 |
| economy | 5275 | 1.735 | 3.599 | 6.20 | 33.55 | 27.67–44.45 | 0.00 | 64.44 |
| redis | 3837 | 2.040 | 3.925 | 8.38 | 24.59 | 37.65–58.21 | 0.00 | 75.95 |
| postgres | 5835 | 1.272 | 3.321 | 7.02 | 37.85 | 117.29–155.54 | 0.00 | 264.84 |
| mongodb | 2581 | 2.832 | 7.532 | 15.08 | 78.57 | 172.17–212.04 | 0.00 | 185.11 |
| sqlite | 3816 | 0.326 | 0.680 | 3634.87 | 7.39 | 35.21 | 0.00 | 632.99 |

PostgreSQL led eight-client throughput. EMDA exceeded Redis, SQLite
and MongoDB throughput in this case. SQLite had much lower p99 and
CPU consumption, alongside occasional long stalls. With a single client
SQLite led throughput by a wide margin. Disk writes for EMDA were lower
than SQLite's for both workloads. There is no general performance win.

## Reproduce

Use the [driver](../../../scripts/benchmarks/kv_competitors/README.md)
at `ff40ed1b` on a disposable ext4 checkout with the pinned container
images available. Use the tagged Python SDK and an absolute path to
the verified executable. Install the drivers in a fresh private directory
inside the pinned Python image as in the [mixed lab](../2026-12-12-kv-mixed).
Here the versions were psycopg and psycopg-binary 3.3.7, redis 6.4.0,
pymongo 4.15.5 and dnspython 2.9.2. The requested settings were SQLite
WAL FULL, Redis AOF always, PostgreSQL synchronous commit, MongoDB
journaled and EMDA durable writes. These have distinct recovery contracts.

```sh
set -e
for n in 1 8; do
  order="ordinary postgres sqlite redis mongodb economy"
  if [ "$n" = 8 ]; then order="economy mongodb redis sqlite postgres ordinary"; fi
  mkdir "$out/run-$n"
  for engine in $order; do
    python3 -B scripts/benchmarks/kv_competitors/docker_lab.py "$engine" \
      --binary "$server" --emda-runtime python --drivers "$drivers" \
      --equal-total --clients "$n" --ops 2000 --preload 1000 --rounds 3 \
      --value-bytes 64 >"$out/run-$n/$engine.json"
  done
  python3 -B -m scripts.benchmarks.kv_competitors.report "$out/run-$n" --include-driver
done
```

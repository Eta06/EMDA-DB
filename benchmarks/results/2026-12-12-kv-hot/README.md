# Concentrated reads and overwrites on Atlas Linux

One diagnostic run per engine on a shared host. The [small mixed trial](../2026-12-12-kv-mixed)
documents the image pins, driver setup, persistence and transport differences.
EMDA used the Linux build of aad4bbdd. Each client preloaded 1,024 keys and
then issued 6,000 operations with 64-byte values. Of hits and overwrites, 90%
target the first tenth of live slots within that client's partition. Deletes
remain uniform, with the last live key filling a vacated slot. The hot set
changes over time. Clients never contend for the same key.

| Engine | ops/s | p50 ms | p99 ms | Peak MiB |
|---|---:|---:|---:|---:|
| [ordinary](ordinary.json) | 4858 | 1.91 | 4.14 | 8.64 |
| [economy](economy.json) | 4942 | 1.67 | 4.88 | 13.29 |
| [postgres](postgres.json) | 5586 | 1.24 | 5.30 | 112.95 |
| [redis](redis.json) | 3957 | 1.97 | 3.76 | 16.13 |
| [mongodb](mongodb.json) | 2429 | 2.87 | 10.77 | 157.93 |
| [sqlite](sqlite.json) | 3758 | 0.32 | 0.80 | 43.78 |

All plans had identical digests. Each engine checked 19,064 reads and
verified 10,741 live keys and 7,205 deletions with zero mismatches.
The latency window omits setup and final checks. Memory is the container
peak across phases, including page cache. SQLite includes Python client
memory while network servers exclude it. EMDA uses TLS, other servers
use plain loopback TCP. Separate builds and a worker test overlapped parts
of the fixed run order. These results cannot establish comparative memory
efficiency or a general ranking. There was no cache flush.

Use the previous trial's Docker setup, drivers and build flags, then run
the following in a private checkout, redirecting to new files.

```sh
out=$(mktemp -d)
for e in ordinary economy postgres redis mongodb sqlite; do
  python3 scripts/benchmarks/kv_competitors/docker_lab.py "$e" --binary target/release/emda-server --drivers "$drivers" --clients 8 --preload 1024 --ops 6000 --rounds 1 --hot-set > "$out/$e.json" || exit 1
done
```

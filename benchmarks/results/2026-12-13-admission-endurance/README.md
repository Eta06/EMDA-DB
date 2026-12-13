# One hour of mixed traffic with bounded economy waits

Both workers ran concurrently on Atlas Linux x86-64 between 04:58:28 and
05:59:36 UTC on December 13. The server and driver came from
846b289025ffbd54e8e83f13c03c45b6605b79ef. This build reports 0.9.0
but contains changes since the release. Each worker had two CPUs and
no swap. Each client container ran six TLS lanes on disjoint keys.
Only economy enabled the two 250 ms waits and two allocator arenas.

| Measurement | [Ordinary](ordinary.json) | [Economy](economy.json) |
|---|---:|---:|
| Load seconds | 3,607.02 | 3,622.70 |
| Verified reads | 4,191,395 | 1,753,425 |
| Acknowledged mutations | 6,289,589 | 2,633,945 |
| Busy replies | 0 | 6 |
| Grant-zero reclaims | 0 | 120 |
| Worker memory limit, MiB | 512 | 64 |
| Load peak, MiB | 494.90 | 13.28 |
| Highest sampled anonymous memory, MiB | 18.70 | 5.66 |
| Restart peak, MiB | 8.82 | 9.50 |
| OOM events | 0 | 0 |
| CPU µs per completed operation | 197.19 | 191.53 |
| Device bytes written per acknowledged mutation | 3,323 | 4,302 |
| Slowest successful request, ms | 2,525.27 | 1,020.04 |

Each worker checked 8,192 keys per data type after load and again after
a clean restart. Model digests and missing counts agreed across restart.
The hot set was small. This run does not cover power loss or same-key races.
CPU and device I/O include maintenance and other work in the worker
cgroup. The profiles completed different mixes of requests.

Economy returned two busy replies in each of KV, documents and SQL.
The SQL counters show one expired statement wait and one storage refusal.
Median reclaim took 159.27 ms and the longest took 278.24 ms. The highest
successful per-lane, per-operation p99 was 19.28 ms for economy SQL.
The [shipped run](../2026-12-13-09-shipped/endurance) recorded 12,399
economy busy replies, but its longest successful economy request was
248.56 ms. Here one KV delete took 1,020.04 ms. The wait budgets apply
to specific admission stages, not the whole request. Keep them opt-in.
Build, settings and host activity differed between runs. A paired trial
would be needed to attribute changes in throughput or latency.

## Reproduce

In a fresh Linux scratch directory with Docker and the pinned images
available locally, extract the source revision above. Copy the
[build script](../2026-12-13-reclaim-wait/build.sh) and [run script](run.sh)
into that directory. Run `sh build.sh` then `sh run.sh`. The command runs
both workers concurrently and writes one report per profile.

Both report checksums matched after transfer. To repeat the independent
check from the repository root with the verifier at bef1801e or later,
run the following command.

```sh
dir=benchmarks/results/2026-12-13-admission-endurance
python3 scripts/benchmarks/kv_competitors/verify_soak.py "$dir/ordinary.json" "$dir/economy.json" \
  --binary-sha256 eade23ea5e9cd467da9a27b0fda9de1a0a8efbc0679b4a31e0ad5504e5e5d147
```

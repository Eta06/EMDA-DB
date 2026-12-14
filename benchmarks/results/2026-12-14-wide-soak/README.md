# One hour of mixed load with maximum-width KV batches

On Atlas Linux x86-64, six TLS lanes per profile completed 13,674,527
CRUD requests across both servers. Each profile also acknowledged 120
atomic writes of 64 distinct 1 KiB values on dedicated keys. All 242
batch reads per profile matched the expected revision, including the
reads after load and after clean restart. Both checks of all 24,576
model positions per profile matched, including expected absences.

| Measurement | [Ordinary](ordinary.json) | [Economy](economy.json) |
|---|---:|---:|
| Timed seconds | 3,609.63 | 3,627.01 |
| Successful reads | 3,848,620 | 1,618,973 |
| Acknowledged mutations | 5,774,871 | 2,432,063 |
| Busy replies, KV / documents / SQL | 0 / 0 / 0 | 2 / 2 / 3 |
| Worst success bucket p99, ms, KV / documents / SQL | 8.080 / 8.162 / 6.042 | 17.912 / 15.347 / 24.290 |
| Longest successful call, ms | 1,840.042 KV update | 1,834.738 SQL update |
| Load cgroup peak / limit, MiB | 465.00 / 512 | 13.07 / 64 |
| Highest sampled anonymous memory, MiB | 19.58 | 5.52 |
| Restart peak, MiB | 7.41 | 7.03 |
| OOM events | 0 | 0 |
| CPU µs per completion | 222.60 | 216.63 |
| Device bytes written per acknowledged mutation | 3,327.74 | 4,318.20 |

The two servers ran concurrently with two CPUs each and no additional
swap. Each used 8,192 keys per API and 120 cycles of 30 seconds plus
probe and maintenance time. Economy used two allocator arenas and
**nondefault 250 ms waits for both reclaim and admission**. Its 120
grant-zero reclaims took 170.48 ms by median and 336.82 ms at maximum.
Two exceeded 250 ms. SQL counters recorded one storage refusal and two
statement queue expirations. Workers pause 10 ms on busy and move on.
The atomic probes fail on refusal and have no retry. Each cycle reads
the new batch back immediately and again after reclaim on economy.
Ordinary performs both reads without maintenance.

Read, write and latency counts exclude probes, setup and verification.
Each p99 is the highest individual worker/action p99 for that API.
Server CPU and device totals include the whole load container lifetime
through verification. Peak memory includes file cache and excludes
the driver. The two longest updates warrant investigation. This driver
predates [per-call maximum timing](../2026-12-14-wide-admission/), so
the overlap of these events with each other and reclaim is unknown.
Clean restart does not exercise process loss or physical power loss.
Repeat on the signed candidate.

## Reproduction

[Run log](run.log) with scratch path removed, December 14, 2026 UTC.
Use [soak.sh](soak.sh) from a fresh disk-backed checkout of `86e3182e`
with the pinned Debian and Python images available to Docker. Supply
the [unsigned d0eae661 package](../2026-12-14-dependencies/) as
`candidate.tar.gz`. Its executable uses the Rust sources at `1a484b43`.
The launcher verifies both hashes. The version label alone cannot
distinguish this archive from the published 0.9.0 release.

The checked-in [summary](verified.json) was independently reproduced
with the stricter verifier at `cc9cda38`. From this directory run

```sh
set -eo pipefail
shasum -a 256 -c SHA256SUMS
python3 -B ../../../scripts/benchmarks/kv_competitors/verify_soak.py \
  ordinary.json economy.json --require-atomic-probe \
  --binary-sha256 d883f5718098e72d708974220149f821e1f390d7eeba79a2e814709b419701d9 | diff - verified.json
```

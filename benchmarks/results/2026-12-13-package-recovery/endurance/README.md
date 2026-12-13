# One-hour mixed load and clean restart on both profiles

The [private Linux package](../README.md) built from 2ba662ff completed
both runs on AtlasServer. The binary SHA-256 matches [BUILD-INFO](../BUILD-INFO.json).
This build predates the 2f63683d point-frame change.

| Result | [Ordinary](ordinary.json) | [Economy](economy.json) |
|---|---:|---:|
| Load seconds | 3606.61 | 3624.02 |
| Successful reads | 3,827,745 | 1,610,544 |
| Acknowledged writes | 5,743,951 | 2,419,636 |
| Busy refusals | 0 | 16 |
| Reclaims | 0 | 120 |
| Cgroup peak MiB during load | 453.29 | 12.96 |
| Maximum sampled anonymous MiB | 18.93 | 5.39 |
| Cgroup peak MiB after restart | 6.87 | 9.50 |
| OOM events | 0 | 0 |
| Keys checked per verification | 24,576 | 24,576 |

All 13,601,876 successful operations exclude refused requests. Economy
recorded six KV, six document and four SQL busy replies. The driver left
the expected state unchanged on refusal and paused 10 ms before continuing.
Reclaim median was 169.46 ms and maximum 357.18 ms. The client verified
8,192 slots per data model before shutdown and after a clean restart,
including deleted and missing keys. Expected state hashes and absence
counts matched across each restart. These are final-state checks, not an
independent record of every intermediate write or a physical power cut.

## Method

Run [run.sh](run.sh) once in a fresh export of the indicated revision
with the unpacked package under `package/` and the pinned Python runtime
image cached. Each server had two CPUs and no swap. Ordinary had a 512 MiB
ceiling. Economy had 64 MiB, two malloc arenas and opt-in 250 ms admission
and reclaim waits. Each ran six TLS client lanes in a separate client
container over 120 intervals of 30 seconds. Both servers shared the host
with each other, unrelated services, recovery and certificate tests, builds
and the first [point-read measurements](../../2026-12-13-point-frame/).
These conditions do not support an isolated throughput comparison.
Memory peaks include file cache. The ordinary file cache alone reached
415.83 MiB at a sample. The client processes are outside those budgets.

Recheck the [report digests](run.log) and [summary](verified.json) from
this directory with the repository's verifier:

```sh
set -eu
tail -2 run.log | sha256sum -c -
python3 ../../../../scripts/benchmarks/kv_competitors/verify_soak.py ordinary.json economy.json \
  --binary-sha256 eab33cb23eccf270fc9197024a68bfd341330d2bcaab9103e6d2971cbf74ef99 | cmp - verified.json
```

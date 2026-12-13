# One hour with both published 0.9.0 worker profiles

Two concurrent runs on Atlas Linux x86-64 from 23:38:35 UTC December 12
to 00:39:44 UTC December 13, 2026 used the [published binary](../README.md).
Each worker had two CPUs, ext4 scratch and no swap. Each had six TLS
clients in a separate container outside its memory limit. Workers shared
the host with builds and read benchmarks. These timings cannot isolate a
change from 0.8.0.

| Load | [Ordinary](ordinary.json) | [Economy](economy.json) |
|---|---:|---:|
| Seconds | 3,606.85 | 3,624.63 |
| Verified reads | 3,915,077 | 1,648,160 |
| Acknowledged inserts, updates and deletes | 5,874,497 | 2,475,988 |
| Busy replies | 0 | 12,399 |
| Grant-zero reclaims | 0 | 120 |
| Worker limit, MiB | 512 | 64 |
| Worker cgroup peak, MiB | 457.78 | 13.49 |
| Highest sampled anonymous memory, MiB | 18.95 | 6.08 |
| Highest sampled file memory, MiB | 425.55 | 5.62 |
| Restart peak, MiB | 6.73 | 7.82 |
| OOM events | 0 | 0 |

The six lanes operated on disjoint keys. Busy replies left the reference
model unchanged and are excluded from successful operations. Economy
used two allocator arenas. Reclaim took 177.08 ms at the median and
408.70 ms at most. Each profile verified all 24,576 KV, document and SQL
positions after load and again after a clean restart. The model digests
and per-type missing counts matched within each profile. This covers a
small live set with hot keys. Power loss, overlapping writers on the
same key and a working set larger than memory require separate trials.

## Reproduce

Use the v0.9.0 scripts and SDK on Linux with Docker and the Python image
pinned in the reports. Set TMPDIR to a private ext4 directory and server
to the absolute path of the verified Linux executable.

```sh
set -eu
lab=scripts/benchmarks/kv_competitors/soak.py
python3 -B "$lab" "$server" ordinary --emda-runtime python --memory-mib 512 --cycles 120 --interval 30 >ordinary.json &
a=$!
python3 -B "$lab" "$server" economy --emda-runtime python --memory-mib 64 --cycles 120 --interval 30 >economy.json &
b=$!
rc=0
wait "$a" || rc=1
wait "$b" || rc=1
exit "$rc"
```

To check the archived pair from the repository root, use the verifier
from c391a19f or later.

```sh
r=benchmarks/results/2026-12-13-09-shipped/endurance
python3 -B scripts/benchmarks/kv_competitors/verify_soak.py "$r/ordinary.json" "$r/economy.json" \
  --binary-sha256 60f1d0c1f1ffc544a6a0d77db87e9e983a7423e8ad91bfd705fba4fcf4f8e9b6
```

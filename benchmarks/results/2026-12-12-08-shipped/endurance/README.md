# One hour on the shipped 0.8.0 worker

Two simultaneous runs on Atlas on December 12, 2026 used the [published
archive](../README.md). The binary SHA-256 in both reports is
`2744a18d65e1249b1cacb2fb77763ab270044b88da759f35ba9144579e87472d`.
The workers shared ext4 and the machine with other activity. Each had two
CPUs and no swap. Six TLS clients per worker ran in separate client
containers outside the worker memory budgets. The economy worker used
`MALLOC_ARENA_MAX=2`. Both started with 8,192 keys in each of KV,
documents and SQL. Clients used disjoint subsets, favoring hot keys.

| Load phase | [Ordinary](ordinary.json) | [Economy](economy.json) |
| --- | ---: | ---: |
| Elapsed seconds | 3,606.95 | 3,623.81 |
| Acknowledged inserts, updates and deletes | 6,067,095 | 2,553,255 |
| Verified reads | 4,043,734 | 1,699,423 |
| Busy replies across all operations | 0 | 11,812 |
| Grant-zero reclaim calls | 0 | 120 |
| Worker memory limit in MiB | 512 | 64 |
| Cgroup peak in MiB | 473.93 | 13.18 |
| Highest sampled anonymous memory in MiB | 18.77 | 5.70 |
| Highest sampled file memory in MiB | 439.49 | 3.79 |
| OOM events | 0 | 0 |

The totals sum the six worker counts and exclude preload and final
verification. Busy replies leave the model unchanged. The client pauses
10 ms and continues with its next operation. Economy reclaim took a
median 170 ms and at most 302 ms. Both workers verified all 24,576
positions against their own acknowledged models after load and again
after a clean restart. Missing counts and model digests matched across
the restart. No power interruption or process kill was attempted here.

Memory samples are ten seconds apart and maxima need not coincide.
The ordinary worker retained much more file cache while its logs grew.
The small live set and repeated reads from cache do not characterize
larger data, competing writers on a shared key, or deployments without
planned maintenance. These runs do not measure total client cost.

## Reproduction

The original run used the tagged scripts and SDK with one local change
to the lab. Its worker container used the same pinned Python image as
the driver (`DEB = PY` in the lab module), since the glibc 2.36 runtime
could not launch the published binary. The image used glibc 2.41 and was
`python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`.
The later harness at `276ac947` exposes this choice and checks the binary
before starting. From that checkout with the image cached, set TMPDIR
to a private ext4 directory and server to the absolute binary path.

```sh
lab=scripts/benchmarks/kv_competitors/soak.py
python3 -B "$lab" "$server" ordinary --emda-runtime python --memory-mib 512 --cycles 120 --interval 30 >ordinary-rerun.json &
ordinary_pid=$!
python3 -B "$lab" "$server" economy --emda-runtime python --memory-mib 64 --cycles 120 --interval 30 >economy-rerun.json &
economy_pid=$!
wait "$ordinary_pid" && wait "$economy_pid"
```

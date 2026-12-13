# Ordinary TLS writes with 40% reads

**Keep the current commit policy.** The [write-only gain](../README.md)
did not carry over to steady mixed traffic. Gathering lost both adjacent
steady comparisons on throughput, write p99 and CPU per operation.
It cut sync counts by just 7.1% in steady traffic. Only 195 of 662 waits
reached their target. Burst write p99 also regressed in both pairs.
With clients leaving, throughput improved in one of two pairs.

| Four clients, control → gathering | Active ops/s | Wall ops/s | Write p99 ms | Server CPU µs/op | Peak KiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Steady | 2909 → 2357 | 2909 → 2357 | 3.97 → 5.13 | 126 → 178 | 9736 → 7906 |
| Burst | 2506 → 2639 | 1543 → 1591 | 4.06 → 4.69 | 152 → 140 | 8542 → 7990 |
| Depart | 2157 → 2518 | 2157 → 2518 | 3.68 → 3.77 | 121 → 110 | 7982 → 7838 |

All 12 measured trials completed without a mismatch or OOM kill.
They checked 19,200 GETs during load and 22,272 key states after restart.
The 28,800 measured writes exclude seed writes. These results apply
only to the experimental policy on this host.

## Scope and controls

This is a screening experiment on the ordinary profile. Both arms used
the [previous experimental build](../README.md), SHA-256
`40aeba36a389e9d87a692a2e67854ea3b9395cbd600ad41091832afde91ab882`.
Each pattern uses one control/probe/probe/control cycle on Linux x86-64.
Each server has two CPUs, a 512 MiB limit and no swap. Four Python
processes share two client CPUs and use independent TLS sessions.
The 800-operation smoke runs are excluded from all reported results.

Every 4,000-operation trial contains 40% GET and 20% each insert,
overwrite and delete with 64-byte values. Each process owns its keys
and verifies every GET against its own model. Initial data is seeded
in a separate process. A clean restart after each trial verifies all
1,056 live keys, all 800 deletions and the exact key listing.
No cross-client conflicts, abrupt crashes or physical power loss were tested.

Steady clients run continuously. Burst clients synchronize every 20
operations after a 20 ms pause. Departing clients run 400, 800, 1,200 and
1,600 operations respectively. Active throughput omits gaps between
bursts. Wall throughput includes them. The CPU delta includes pauses,
excludes startup and is sampled by the clients from the server cgroup.
Memory peak covers the load server's lifetime up to sampling, including
startup and file cache. Percentiles are medians of two trial percentiles
per arm. A larger campaign would be needed for a reliable tail estimate.

## Replay

Run `python3.15 -B verify_mixed.py` here to validate the archived
measurements. Run `python3.15 -B -m unittest test_mixed_report` to check
rejection of inconsistent resource, load and recovery counters.

For live Linux runs, follow the [build steps](../README.md#reproduction)
through copying the server into the lab. Copy this directory's
`gather_mixed.py`, `run-screen.sh` and `verify_mixed.py` there. Use
a disk-backed lab with cgroup v2 and readable per-container counters.

```sh
python3 -B gather_mixed.py --binary server --sdk sdk/python --work work \
  --cycles 1 --ops 800 --profiles ordinary > smoke.jsonl
sh run-screen.sh
python3.15 -B verify_mixed.py
```

For the driver tests use a local probe build and matching SDK with
Python 3.15 and hybrid TLS support. Two tests need these variables.
The simulated Docker test exercises plumbing only.

```sh
PROBE_BINARY=/absolute/path/to/server PROBE_SDK=/absolute/path/to/sdk/python \
  python3.15 -B -m unittest test_gather_mixed
```

# Economy with a dedicated 64 MiB server cgroup

All 16 Linux launches completed with no reported OOM or OOM kill.
The server reached a **64.17–64.41 MiB** cgroup peak during writes
despite a verified 64 MiB memory.max and zero swap. All 16 recovery
peaks were exactly 64 MiB. Reserve headroom for a strict physical budget.

The [previous trial](../2026-12-14-deadline-queue/) lost a shared
64 MiB container with four Python processes. Here the client group
alone peaked near 36 MiB by median. Separate budgets let the server
finish the workload under its own limit. The earlier OOM's cause
remains unproven. CPU allocation, timing instrumentation, cache state,
payload generation and restart procedures also changed.

| Workload | Replay | Keys/s | p50 ms | p99 ms | Max ms | >50 ms | Server CPU ms | Server anon MiB | Client peak MiB |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Insert | off | 10,013 | 5.59 | 17.33 | 168.72 | 49 | 2,590 | 4.75 | 35.92 |
| Insert | on | 9,667 | 6.35 | 15.40 | 32.97 | 0 | 2,489 | 4.64 | 36.04 |
| Overwrite | off | 10,328 | 5.66 | 12.02 | 155.25 | 49 | 2,458 | 2.37 | 36.09 |
| Overwrite | on | 10,204 | 5.92 | 13.10 | 26.88 | 3 | 2,517 | 2.49 | 36.08 |

Medians across four launches per cell, except counts above 50 ms
summed over 12,800 calls per cell. A call writes 16 keys. CPU includes
startup and warmup, and anonymous memory is sampled after load.
Replay lowered the maximum in all eight pairs. The worst observed
call fell from 202.67 to 75.05 ms. Only three pairs improved p99.
Keep replay opt-in. All 24 expected background publications completed.

## Scope and replay

Unsigned Linux x86-64 release build from `a7a74a2e`, built with
[build.sh](../2026-12-14-delta-publish/build.sh). No server patch.
The [driver](../../../scripts/benchmarks/kv_competitors/isolated_atomic.py)
used four independent Python writers, persistent hybrid TLS sessions
and 4 KiB values. Server CPUs 2–3 and client CPUs 4–5 had separate
64 and 128 MiB limits respectively. Both groups had swap disabled.
Foreground and worker runs alternated within each workload in AB BA BA AB
order. Each server was killed after client exit and counter sampling.
A fresh server and client verified 411,664 final values across 16 restarts,
including warmups. This preserves the kernel and cache and only checks
the last revision of overwritten keys.

See the [lab instructions](../../../scripts/benchmarks/kv_competitors/README.md#separate-economy-and-client-memory-budgets)
for the live command. Run `shasum -a 256 -c SHA256SUMS` and
`python3 -B analyze.py` here for offline review. The analyzer checks
trial order, limits, OOM events, percentiles, exits, publication and
verification counts. The live driver checks the returned bytes.

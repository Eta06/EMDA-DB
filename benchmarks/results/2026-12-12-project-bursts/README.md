# Synchronized idle wakes in one shared process

Atlas Linux, server built from 2db2e558 using the [mixed KV build](../2026-12-12-kv-mixed).
This is one EMDA server with 24 small projects. It exercises in-process
storage sleep, separate from [systemd worker suspension](../2026-12-12-harbor-auto-idle).
The process and its allocator remain alive while all projects are closed.

The server had two CPUs, 64 MiB, no swap and MALLOC_ARENA_MAX=2. The client
ran outside that limit. There were 12 ordinary projects (weight 1) and 12
economy projects (weight 2). Both the simultaneous wake limit and the total
weight limit were two, with a queue of four. The idle timeout was 500 ms.
Each project stored one KV, one document and one SQL row using the same
names, with a different value for each project.

| Phase | Burst | First reads accepted / busy | Longest first read (ms) | All observed closed after verification (s) |
|---|---:|---:|---:|---:|
| Initial | 1 | 11 / 13 | 8.87 | 0.609 |
| Initial | 2 | 9 / 15 | 7.75 | 0.602 |
| Initial | 3 | 11 / 13 | 9.12 | 0.637 |
| Restart | 1 | 10 / 14 | 43.18 | 0.615 |
| Restart | 2 | 10 / 14 | 7.88 | 0.565 |
| Restart | 3 | 9 / 15 | 7.47 | 0.590 |

The barrier synchronized 24 TLS sessions after connection setup. Timing
includes successful and refused first reads. No failed first request was
retried in the timed burst. The verifier then read every model sequentially
and checked every value, including projects whose first request was busy.
All 48 cross-project credential checks were denied without opening storage.
Both stop requests exited cleanly. Peak memory was 7.41 and 6.98 MiB,
including the page cache. No OOM occurred.

[Raw report](fleet.json) includes per-project responses and cgroup counters.
The worker's tiny dataset and the aggregate success count cannot establish
fairness or limits for larger tenants. This is a short test of admission,
isolation and idle behavior. To repeat on Linux with Docker and OpenSSL, run
`python3 scripts/benchmarks/kv_competitors/fleet.py target/release/emda-server`.

## Additional neighbor load on 0.7.0

Repeat with `--pressure` on aad4bbdd. [Results](pressure.json) cover two
busy projects (four writers each), 22 independent readers on 22 neighboring
projects and 16 parked sessions. The first harness tried sending another
status request after the one-second inter-frame timeout and got EOF. The
final harness waits for EOF without sending anything on the parked sockets.
All 16 closed in each phase. No failed operation was retried.

| Phase | Reads accepted / busy | Writes accepted / busy | Worst reader p99 ms | Worker peak MiB |
|---|---:|---:|---:|---:|
| Before restart | 2816 / 0 | 4096 / 0 | 20.122 | 9.54 |
| After restart | 2816 / 0 | 4095 / 1 | 15.712 | 8.66 |

All eight writers' last acknowledged values survived the restart. All
reader values matched. This is a short control with small projects and
independent keys. It does not test a whole fleet of isolated workers,
shutdown under sustained writes or hard scheduling fairness.

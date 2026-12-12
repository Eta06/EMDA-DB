# Maximum configured project count on one worker

Atlas Linux, server at 711a5095 (same release executable as the
[4 KiB comparison](../../2026-12-12-kv-4k)), two CPUs, 64 MiB, no swap.
One worker handled 64 ordinary and 64 economy projects on 128 TLS
connections. Each held KV, a document and a SQL row under matching names,
plus four distinct 64 KiB KV values per tenant (32 MiB combined).
The 500 ms idle interval, two concurrent opens, weight budget of two and
alternating project weights of one and two stayed fixed.

After connecting, 128 clients synchronized their first KV read. Each
requested its own closed project once. After each wave, a sequential
verifier read every value and checked all stores closed again. The
pressure phase used 16 parked sessions, eight writers on two projects
and 22 neighboring readers on 22 other projects. After a clean process
restart the same checks ran against the existing data, including each
writer's last acknowledgement. Each phase also checked 128 denials with
a neighboring tenant's token and observed no storage wake.

A [pilot](pilot.json) with four queue slots accepted 249 of 768 timed
first reads. The first 128-slot trial stopped on an explicit busy refusal
in the **untimed** sequential sweep. The sweep may outlast the idle
interval. The revised driver records the affected projects and permits
up to two seconds of retries on explicit busy during these read-only checks.
The synchronized bursts never retry. The revised runs used 128 slots first.

| Queue | Phase | Accepted / 384 | Busy | Slowest first read ms | Worker peak MiB | Worst neighbor p99 ms |
|---|---|---:|---:|---:|---:|---:|
| [4](q4.json) | Initial | 123 | 261 | 51.73 | 51.12 | 20.849 |
| 4 | Restart | 127 | 257 | 46.88 | 15.32 | 18.723 |
| [128](q128.json) | Initial | 384 | 0 | 155.84 | 50.55 | 18.767 |
| 128 | Restart | 384 | 0 | 206.57 | 15.67 | 14.447 |

All final verification sweeps completed without retries. Each pressure
phase completed 4,096 writes and 2,816 neighboring reads without refusal.
Every parked session reached EOF. All values matched and no OOM was
reported. Memory includes file cache charged to each new cgroup. Restart
can reuse cache from the first run. No host cache flush was performed.
Queued requests occupy connections. This setting can leave no slots for
other traffic. These cold-start bursts do not cover multiple worker
processes, a live ownership transfer or an extended mixed workload.

Repeat on Linux with the driver at 38a0c163. Use the SDK at 711a5095
to match these runs.

```sh
for slots in 128 4; do
  python3 scripts/benchmarks/kv_competitors/fleet.py target/release/emda-server \
    --projects 128 --pages 4 --pressure --queued-wakes "$slots" > "q$slots.json" || exit 1
done
```

## Shutdown with all projects open

[Raw report](open-shutdown.json) from Atlas on Linux, using the release
build of `18879dc3` with `server,packed-sql`, two CPUs, 64 MiB, swap off
and `MALLOC_ARENA_MAX=2`. A separate client loaded 64 ordinary and 64
economy projects sequentially. Each held a KV marker, four 64 KiB binary
values, a document and an SQL row. The client verified all data and
observed every project open before each stop. The idle timeout was 120 s.

| Phase | Open | Economy worker joins | Docker stop ms | Pre-stop peak MiB |
|---|---:|---:|---:|---:|
| Load | 128 | 64 | 98.46 | 42.63 |
| Restart and read back | 128 | 64 | 92.55 | 7.81 |

Both containers exited with code zero. No worker stop records appeared
before SIGTERM. Each emitted 64 records after worker join with zero
worker errors. This counts records without identifying individual projects.
Stop timings include Docker control overhead. Neither pre-stop cgroup
sample reported an OOM. Cache charges can stay with a prior cgroup across
restart. No clients were still writing at shutdown. This complements the
concurrent pressure tests above and does not exercise host power loss.

```sh
python3 scripts/benchmarks/kv_competitors/fleet.py target/release/emda-server \
  --open-shutdown --projects 128 --pages 4
```

# Linux SQL point reads after the response change

Compared c112da9b to b4591093 on Atlas Linux x86-64. The baseline executable
matches the [earlier series](../../2026-12-13-sql-linux) by SHA-256.
The candidate includes two-statement caching, the 17-byte comparison
and SQL response construction. This comparison measures their combined
effect. See the [macOS comparison](../README.md) for an isolated change.

Each ABBA cycle used four fresh servers, 512 rows and one TLS client in
a separate container. Each process ran 5,000 timed queries per schedule
after 128 warmups. All 1,200,000 timed responses across 80 processes
matched. No OOM occurred, with a maximum cgroup peak of 9.70 MiB under
a 64 MiB limit without swap. The small working set fits in memory.

Changes compare arm medians. CPU is server CPU per 1,000 requests.
Wins count adjacent pairs with lower CPU in the second arm.

| Series | Statements | Throughput | CPU | p99 | CPU wins |
|---|---:|---:|---:|---:|---:|
| [Default](linux.json) | 1 | −0.30% | −0.76% | −1.02% | 4/8 |
| Default | 2 | +12.27% | −24.98% | −7.96% | 8/8 |
| Default | 3 | −6.31% | +7.21% | +8.76% | 3/8 |
| [Pinned baseline vs itself](control.json) | 1 | +2.31% | −2.71% | −1.79% | 10/16 |
| Pinned baseline vs itself | 2 | −0.12% | +1.13% | −0.31% | 9/16 |
| Pinned baseline vs itself | 3 | +4.45% | −4.08% | −2.92% | 11/16 |
| [Pinned](pinned.json) | 1 | +5.33% | −9.02% | −2.91% | 12/16 |
| Pinned | 2 | +24.32% | −32.80% | −18.73% | 16/16 |
| Pinned | 3 | +6.35% | −6.30% | −6.22% | 10/16 |

The two-statement workload used less CPU in all 24 comparison pairs.
The earlier single-statement slowdown did not consistently reproduce.
The three-statement result changed direction with placement. Host load
was uncontrolled. The same-binary control illustrates variability in a
separate time window and cannot set an upper bound on noise. Recheck
both controls before drawing a production conclusion.

## Reproduction

Follow the [earlier setup](../../2026-12-13-sql-linux) through the
driver.sh step, replacing candidate revision 26dd933c with b4591093.
Copy [control.sh](control.sh) into the scratch directory. After driver.sh
run these commands there. Both pinned series use CPUs 4 and 5 for the
server and CPU 6 for the client. The control passes the same baseline
path to both arms. Analyze each series separately.

```sh
sh control.sh
sh pinned.sh
for report in linux.json control.json pinned.json; do
    python3 compare.py "$report"
done
```

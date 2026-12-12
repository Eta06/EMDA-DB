# Concurrent maintenance with KV, documents and SQL

[Raw counters and per-reclaim results](report.json) from Atlas Linux,
8f87622c optimized server with `server,packed-sql`. The server alone
ran with two CPUs and 64 MiB, no swap. Six independent TLS writers
cycled over disjoint key ranges within each model. An administrator
requested grant-zero reclaim after each ten-second interval.

| Model | Acknowledged | Busy | Successful p99 ms | Successful max ms |
|---|---:|---:|---:|---:|
| KV | 275984 | 111 | 2.266 | 6.883 |
| Document | 270230 | 111 | 2.319 | 8.089 |
| SQL | 258116 | 108 | 2.351 | 8.098 |

All 12 reclaims completed, the slowest taking 59 ms. The writing phase
lasted 120.67 seconds. All 1,536 final values matched the last acknowledged
write per key. A busy response advanced the request sequence without
changing the model. Peak cgroup memory was 10,313,728 bytes and OOM
events were zero. This small working set does not establish long-term
stability, a latency bound for large projects, or restart safety.

Run on a disposable Linux Docker host with the images from
[the lab driver](../../../scripts/benchmarks/kv_competitors/docker_lab.py).

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server
python3 scripts/benchmarks/kv_competitors/maintenance.py target/release/emda-server --keys 512 --cycles 12 --interval 10
```

## Five-minute extension

The [second run](extended.json) used the same binary, resource limits
and client code with `--keys 4096 --cycles 20 --interval 15`. All 12,288
final values matched after 1,966,282 acknowledged writes and 1,287 busy
replies. The writing window lasted 302.44 seconds. The slowest grant-zero
reclaim took 178.5 ms. Peak memory was 19,415,040 bytes with no OOM.
All 20 reports recorded zero folded runs. These repeated overwrites
exercise log replacement and admission, leaving the delta fold case
to the [larger key-space workload](../2026-12-12-economy-sql-64m).

| Model | Acknowledged | Busy | Successful p99 ms | Successful max ms |
|---|---:|---:|---:|---:|
| KV | 675182 | 430 | 2.352 | 11.065 |
| Document | 663343 | 430 | 2.358 | 9.622 |
| SQL | 627757 | 427 | 2.438 | 9.416 |

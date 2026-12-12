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

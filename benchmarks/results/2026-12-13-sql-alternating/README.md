# Alternating economy SQL point reads

Compared c112da9b to the server and engine changes in this commit on
macOS arm64. Two alternating parameterized queries on the same table
used 15.72% less server CPU per 1,000 reads and delivered 6.85% more
verified results per second. CPU fell in all 12 adjacent pairs. The
single-query control and a three-query cycle changed by less than 1%
in CPU and throughput.

## Six ABBA cycles

Medians of 12 fresh processes per arm in [three.json](three.json).
CPU is server milliseconds per 1,000 requests. RSS is sampled at the
end of each schedule. The p99 column is the median of per-trial p99s.

| Query cycle | Build | Requests/s | CPU | p99 µs | RSS MiB |
|---|---|---:|---:|---:|---:|
| One | Base | 37,271 | 10.404 | 31.98 | 8.31 |
| One | Candidate | 37,202 | 10.438 | 31.96 | 8.29 |
| Two | Base | 34,035 | 13.361 | 36.19 | 8.59 |
| Two | Candidate | 36,367 | 11.261 | 32.29 | 8.47 |
| Three | Base | 34,409 | 13.125 | 35.42 | 8.59 |
| Three | Candidate | 34,532 | 13.052 | 35.19 | 8.52 |

The earlier [four-cycle run](point.json) used the original driver at
c112da9b with only the first two schedules. Alternating CPU fell 16.25%
and throughput rose 7.13%. Both runs used the same two executables.
All 520,000 timed responses passed row and column checks. Paths in the
reports were shortened.

The test uses one persistent Python client over loopback TLS, session
rotation, a fresh 384-row table per process, 128 warmup requests and
5,000 timed requests per schedule. The driver runs schedules in the
order above. Throughput includes client verification. A three-query
cycle exceeds the two syntax slots and exercises eviction. This tests
warm single-client reads on one machine without a memory cap. It gives
no peak-memory or concurrent-service guarantee. The additional parsed
statement and plan can consume heap beyond the 512-byte SQL text cap.

## Reproduction

Build each revision with Rust 1.100.0 and copy each executable to a
distinct path. Use the current driver for the six-cycle comparison.

```sh
cargo build --locked --release --features server,packed-sql --bin emda-server
python3.15 scripts/benchmarks/economy_sql_point.py ./base ./new --cycles 6 --json-out three.json
```

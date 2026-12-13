# Node partitioned SQL reads over loopback TLS

On macOS arm64, Node 24.19.0 queried eight ordinary projects in one
release server built at `20c707df`. Each request opened a new TLS connection.
The same SDK was used for both settings. The driver checks the ordered
columns and rows after every call. Four warm-ups preceded three ABBA cycles
with 20 calls per trial, 120 measured calls per setting.

| Maximum concurrent requests | Median ms | p99 ms | Mean client CPU ms/call |
| ---: | ---: | ---: | ---: |
| 1 (default) | 5.107 | 5.704 | 1.940 |
| 4 | 2.432 | 4.173 | 1.925 |

The pooled median fell 52.4%. The nearest-rank p99 is the second slowest
sample in each group. Client process CPU includes validation. These short
runs measure local elapsed time and say little about tail latency, server
cost, remote networks, cold starts or concurrent callers. Parallel reads
can increase peak worker and connection demand.

Run from the repository root with Python 3.15, OpenSSL and Node 24.19 on PATH.
The [raw trials](results.json) include the server SHA-256 and per-call times.

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server
EMDA_SERVER="${CARGO_TARGET_DIR:-target}/release/emda-server" \
  python3.15 benchmarks/results/2026-12-13-node-fanout/run.py
```

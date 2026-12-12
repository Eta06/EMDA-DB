# Parameterized point reads on a local economy SQL server

On macOS arm64, reusing one bound plan reduced median server CPU per
1,000 repeated queries by 12.2%. Throughput rose 2.9%. Alternating two
different queries produced no clear gain. These results cover a warm
384-row workload on one machine with no memory cap.

| Query schedule | Build | Requests/s | p50 µs | p99 µs | CPU ms/1k | End RSS MiB |
|---|---|---:|---:|---:|---:|---:|
| Repeated | Base | 35,505 | 27.44 | 43.67 | 11.927 | 8.43 |
| Repeated | Candidate | 36,516 | 26.50 | 41.73 | 10.468 | 8.42 |
| Alternating | Base | 33,432 | 29.19 | 45.86 | 13.433 | 8.62 |
| Alternating | Candidate | 33,193 | 29.33 | 47.86 | 13.540 | 8.66 |

Build each revision with Rust 1.100.0 and save the server under a distinct
name. The base used 71679fc7 and the candidate used the production source
of 8e45d292 before the regression tests were appended. The fixture commit
between them changed no engine code.

```sh
cargo build --locked --release --features server,packed-sql --bin emda-server
# After saving both builds, run from the checkout with the benchmark.
python3.15 scripts/benchmarks/economy_sql_point.py ./baseline ./candidate --cycles 4
```

[Raw trials](point.json) include binary and SDK digests. Local paths were
shortened. Each arm has eight fresh processes in four ABBA cycles. Each
process serves a single TLS client, repeated then alternating, with 128
warmups and 5,000 timed requests per schedule. The client rotates sessions
at the protocol cap. All 160,000 timed responses matched. Wall throughput
includes client verification, individual latency excludes verification.
Medians summarize process-level measurements. RSS is sampled after each
schedule. This does not establish a tail-latency guarantee, peak memory,
cold-start performance or capacity under concurrent load.

# Harbor worker connection cost on a warm project

[Raw trials](macos.json) on arm64 macOS with server, SDK and router from
`48c7c0e1632e18a1bb7f4fb5fb868d920f499824`. One sequential client,
one economy worker, 128 keys with deterministic 64-byte values. Sessions
refer to the SDK connection to the first server. Each row gives the median
of four trial statistics, including the median of the four p99s.

| Path | GET/s | p50 µs | p99 µs | Worker CPU µs/GET | Ingress CPU µs/GET | Relay accepts per 512 timed GETs |
|---|---:|---:|---:|---:|---:|---:|
| Direct session | 20,179 | 43.8 | 77.8 | 9.9 | 0.0 | 0 |
| Direct single request | 1,607 | 615.4 | 739.6 | 316.9 | 0.1 | 0 |
| Harbor session | 1,476 | 665.3 | 814.5 | 318.8 | 100.4 | 512 |
| Harbor single request | 794 | 1,247.9 | 1,438.5 | 320.2 | 408.2 | 512 |

All 8,192 measured responses matched. The production Python relay accepted
one Unix socket per Harbor GET even with a persistent client. Ingress
opens a fresh TLS connection through that socket for each forwarded
frame. Worker CPU per GET was close to direct single-request CPU in
both Harbor arms. This measures the cost of the whole connection path,
including socket and handler work. It does not isolate cryptography.

For workloads fetching multiple known keys, test amortizing setup over a
bounded read request with per-key authorization and response size checks.
Holding a worker connection across idle client time would keep the route
active and interfere with drain and scale-to-zero.

## Reproduce

From this report's checkout, with the production sources above unchanged:

```sh
cargo build --locked --release --features server,packed-sql --bin emda-server
python3.15 -B scripts/benchmarks/harbor_read_cost.py target/release/emda-server > trials.json
```

Every arm occupies each position once. The 16 warmups and session opening
are outside each timed interval. Single-request arms establish a new
connection on every call. The timer includes SDK decoding and byte checks.
CPU is process time for the named Rust process, excluding the benchmark
client and relay, which share a Python process. Background polling and
work at interval boundaries can affect the counts. The worker is already
running, with a local lifecycle stub and the real Route, Server and TLS
endpoints. No systemd, network distance, memory cap, CPU quota, cold
wake, contention or disk-pressure claim follows from this run.

## Bounded multi-key reads

[Matched session trials](batch16.json) use the release build and SDK from
the commit adding this section. Use the commands above with
`--count 4096 --batch-size 16`. The two single-connection-per-request
arms are replaced with batched reads over SDK sessions. Each arm reads
the same sequence of keys, with 16 untimed warmup **requests** per trial.
Throughput and CPU below are per key, p99 is per entire request.

| Session | Keys/request | Keys/s | Request p99 µs | Worker CPU µs/key | Ingress CPU µs/key | Relay accepts/trial |
|---|---:|---:|---:|---:|---:|---:|
| Direct | 1 | 40,928 | 50.6 | 6.68 | 0 | 0 |
| Direct | 16 | 273,255 | 73.2 | 0.86 | 0 | 0 |
| Harbor | 1 | 1,543 | 812.2 | 319.10 | 103.43 | 4,096 |
| Harbor | 16 | 29,126 | 715.5 | 20.16 | 6.36 | 256 |

All 65,536 measured values matched. The median Harbor key rate was
18.9 times higher with 16 known keys per request. This workload makes
16 times fewer connections and gives each batch one captured state.
Run-to-run variation is visible even for the direct control across
experiments. Compare arms within this run only. The short batched
trials have fewer tail samples. These numbers do not predict individual
GET latency improvements or throughput on a constrained Linux worker.

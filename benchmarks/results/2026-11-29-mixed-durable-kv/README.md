# Mixed reads and durable writes on Raspberry Pi 5

The fixture compared a write-only control with one point read immediately
after each acknowledged write. Each client used a disjoint key range
and made 1,000 writes. The mixed client read its own just-written key,
checked the entire value, then continued. Separate clients overlapped
reads and writes. Every run reopened or restarted and checked all keys
and values again. The workload uses hot point reads after acknowledgement.

The release fixture used EMDA-DB `212adee1`, bundled SQLite 3.49.1
with WAL and `synchronous=FULL`, LMDB 0.9.36 with data and metadata sync,
and Redis 8.12.0 with AOF and `appendfsync=always`. LMDB used the Python
binding. Redis used the Python client over local TCP. Read and write
samples include each engine's client path and output verification.

The Pi used Linux 6.12 and NVMe ext4. The embedded engines and clients
ran on CPUs 0–1, and Redis ran on CPUs 2–3. Three rounds rotated the
engine order and alternated which of the two modes ran first. The
full runner is in the raw archive.

All 96 runs passed. They checked 336,000
immediate reads and 672,000 keys after reopening.

Each latency cell gives pooled p50 / p95. Completion time is the
median measured wall time across runs, covering all clients. The
Python drivers also include the wait for clients to reach the
starting barrier. Individual request samples start after the barrier.

| Clients | Engine | Mixed read µs | Mixed write ms | Write-only / mixed completion s |
| ---: | --- | ---: | ---: | ---: |
| 1 | EMDA | 1.85 / 6.81 | 1.074 / 1.170 | 1.088 / 1.099 |
| 1 | SQLite | 6.02 / 10.70 | 1.107 / 1.234 | 1.010 / 1.021 |
| 1 | LMDB | 2.57 / 7.54 | 1.001 / 1.050 | 1.031 / 1.034 |
| 1 | Redis | 145.38 / 318.19 | 1.236 / 1.580 | 1.242 / 1.542 |
| 3 | EMDA | 1.50 / 3.74 | 1.925 / 2.224 | 1.842 / 1.710 |
| 3 | SQLite | 4.54 / 8.89 | 0.479 / 1.181 | 2.280 / 2.216 |
| 3 | LMDB | 4.24 / 15.48 | 3.052 / 5.289 | 3.119 / 3.125 |
| 3 | Redis | 1,176.09 / 2,481.90 | 2.122 / 2.617 | 2.240 / 3.123 |
| 8 | EMDA | 1.52 / 3.56 | 2.141 / 2.319 | 2.089 / 2.071 |
| 8 | SQLite | 4.41 / 8.33 | 0.463 / 1.148 | 5.202 / 5.243 |
| 8 | LMDB | 4.13 / 14.96 | 8.150 / 16.651 | 8.326 / 8.425 |
| 8 | Redis | 2,392.67 / 3,549.95 | 2.417 / 3.610 | 2.504 / 5.026 |
| 16 | EMDA | 1.48 / 3.35 | 2.193 / 2.463 | 2.232 / 2.197 |
| 16 | SQLite | 4.54 / 8.17 | 0.463 / 1.140 | 10.038 / 10.240 |
| 16 | LMDB | 3.89 / 15.33 | 16.408 / 34.673 | 16.637 / 16.836 |
| 16 | Redis | 2,627.88 / 4,781.40 | 2.637 / 4.918 | 2.973 / 5.685 |

At 16 clients, EMDA's mixed read median was 1.48 µs and p95 was
3.35 µs. All clients finished in 2.197 s with reads and
2.232 s in the write-only control. The same mixed run issued
16,000 durable writes and checked 16,000 values. These hot reads
can use data already brought into memory by the preceding write.

## CPU and memory at sixteen clients

| Engine | CPU scope | Write-only CPU ms | Mixed CPU ms | Write-only / mixed peak RSS MiB |
| --- | --- | ---: | ---: | ---: |
| EMDA | Whole embedded process | 248.6 | 247.7 | 8.48 / 8.81 |
| SQLite | Whole embedded process | 482.9 | 588.4 | 9.58 / 9.58 |
| LMDB | Whole Python process | 1,116.5 | 1,341.0 | — |
| Redis | Timed client | 2,119.5 | 4,141.1 | — |
| Redis | Timed server cgroup | 407.0 | 753.8 | — |

Whole-process CPU includes fixture setup and reopen verification.
Peak RSS for native drivers is reported by Linux inside the process.

Run a mixed fixture from the repository on the intended filesystem.

```sh
cargo build --locked --release --example durable_kv_write_bench
TMPDIR="$WORK" target/release/examples/durable_kv_write_bench \
  emda 16 1000 1 --read-after-write
python3 -m scripts.benchmarks.durable_kv_write \
  redis "$WORK" 16 1000 1 --read-after-write
```

Use `sqlite` or `lmdb` in the corresponding driver for those engines.
The [raw archive](raw-results.tar.gz) contains the matrix runner,
timings, process resources, build checksums, and macOS smoke output.

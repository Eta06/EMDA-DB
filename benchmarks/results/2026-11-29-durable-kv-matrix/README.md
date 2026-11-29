# Durable key-value writes on Raspberry Pi

The fixture uses 8-byte keys and 64-byte values. Each client writes a
disjoint key range. It issues one singleton write, 1,000 independent
commits, or one atomic request containing 1,000 keys. Each case runs
with one and three clients. Every recorded case reopens or restarts
and verifies the exact expected keys and values.

The embedded controls are EMDA ordinary storage, SQLite 3.49.1 and
LMDB through the Python binding. SQLite uses WAL and `synchronous=FULL`.
LMDB enables data and metadata sync. Redis 8.12.0 uses AOF with
`appendfsync=always` and sync retained during rewrites. Its batch uses
one atomic `MSET`. Redis runs in a disposable local container with
loopback TCP, on CPUs 2–3. The other engines and the Redis benchmark
client run on CPUs 0–1. These timings include different client and
transport paths.

Redis documents the atomicity of [MSET](https://redis.io/docs/latest/commands/mset/)
and when the [always-sync AOF mode](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)
groups writes. The tests used a clean restart on a single node.

## Raspberry Pi comparison

All 72 runs used the same Pi 5 NVMe filesystem and verified 96,048
total key/value pairs after reopening. The EMDA revision was
`93de92ca` before the single-record append change. The p50 request
latencies below pool samples from three rotated rounds, in milliseconds.

| Clients | Work per client | EMDA | SQLite | LMDB | Redis |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | One singleton | 1.092 | 1.126 | 3.302 | 2.157 |
| 1 | 1,000 separate commits | 1.028 | 1.102 | 1.006 | 1.234 |
| 1 | One 1,000-key atomic request | 2.171 | 2.483 | 2.855 | 5.322 |
| 3 | One singleton each | 2.203 | 4.328 | 4.974 | 7.866 |
| 3 | 1,000 separate commits each | 1.930 | 0.463 | 1.040 | 2.219 |
| 3 | One 1,000-key atomic request each | 4.835 | 5.694 | 5.198 | 10.266 |

With three clients and 3,000 separate commits, the median time to finish
all clients was 1.777 s for EMDA, 2.289 s for SQLite, 3.131 s for LMDB and
2.384 s for Redis. SQLite and LMDB had lower request medians. Their
three-client p95 values were 1.210 and 8.947 ms respectively. Throughput
and tail latency can rank engines differently on this workload.

Whole-process CPU for the same three-client workload was 92.8 ms for
EMDA, 109.0 ms for SQLite and 280.9 ms for LMDB through its Python
binding. Redis used 344.4 ms of timed client CPU and 166.6 ms of timed
server cgroup CPU. The embedded CPU figures include setup and reopen.
Process peak RSS in the archive includes the launcher’s pre-exec
footprint. That floor prevents comparing small embedded engine peaks
from this run. The archive retains Redis's own idle RSS readings.

## Single-record append change

The shipped ordinary-log change allocates the I/O vector array only
for a multi-record append. A group containing one encoded record
still checks the witnessed offset and calculates the same location
before append. A large atomic request can also be one encoded record.

In the separately instrumented Mac build, 100 singleton commits
made 816 allocator requests and requested 73,492 cumulative bytes.
Before the change they made 916 requests and requested 75,092
bytes. The three 1,000-key atomic requests saved three allocations
and 48 requested bytes. Both builds verified the committed keys
after reopen.

Three paired uninstrumented Mac rounds gave these median paired
changes. Whole-process CPU includes fixture setup and reopening.

| Workload | Whole-process CPU | Elapsed write window |
| --- | ---: | ---: |
| 1 client, one singleton | +6.74% | −1.70% |
| 1 client, 1,000 separate commits | +9.71% | −0.59% |
| 3 clients, 1,000 separate commits each | −5.80% | +2.11% |
| 3 clients, 1,000-key atomic request each | −4.16% | −1.16% |

The allocation saving is deterministic for a single-record append.
The paired CPU and wall-time results were mixed.

The [raw archive](raw-results.tar.gz) includes all Pi and Mac samples,
the executable and source hashes, the measured engine patch and the
allocation instrument. The [embedded example](../../../examples/durable_kv_write_bench.rs)
and [Redis and LMDB driver](../../../scripts/benchmarks/durable_kv_write.py)
are also available in the repository. Set `TMPDIR` on the intended
filesystem for embedded runs.

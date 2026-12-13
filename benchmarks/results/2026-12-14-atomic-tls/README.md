# Atomic KV inserts through TLS

One client writing 16 keys per commit reached 10,407 keys/s on ordinary
and 11,031 on economy for 64-byte values. Each grouped size beat the
single-put rate in all six matched rounds in both profiles and sizes.
The caller must already have the entries available and accept one
shared outcome. Latency per request rose in every grouped cell. This
does not improve independently acknowledged writes or establish a
ranking against other products.

## Measurements

[Raw trials](measure.json). Medians of six trial rates and of each trial's
nearest-rank request p50. Each trial contains 1,024 unique inserts. The
largest width has only 64 requests per trial.

| Profile | Value bytes | Keys per commit | Keys/s | Request p50 µs |
|---|---:|---:|---:|---:|
| Ordinary | 64 | 1 | 887 | 1085 |
| Ordinary | 64 | 4 | 3414 | 1129 |
| Ordinary | 64 | 16 | 10407 | 1488 |
| Economy | 64 | 1 | 846 | 1138 |
| Economy | 64 | 4 | 3133 | 1215 |
| Economy | 64 | 16 | 11031 | 1360 |
| Ordinary | 4096 | 1 | 653 | 1431 |
| Ordinary | 4096 | 4 | 2262 | 1658 |
| Ordinary | 4096 | 16 | 5095 | 2915 |
| Economy | 4096 | 1 | 633 | 1504 |
| Economy | 4096 | 4 | 2138 | 1780 |
| Economy | 4096 | 16 | 4308 | 3322 |

## Reproduction and limits

On Atlas Linux 6.12.118 x86-64, ext4 on /dev/vda4, use a disposable
checkout of b4f5d6e2. Copy [build.sh](build.sh) and [measure.sh](measure.sh)
to its root, create an empty scratch directory there and run
`sh build.sh && sh measure.sh > results.json` with the pinned images cached.
The run used matching production Rust sources and Python SDK. A test-only
Rust fixture count changed during compilation. Server and SDK hashes are
in the report. The shared test container had two CPUs and 512 MiB including
the driver. This does not qualify a 64 MiB deployment.

The [driver](../../../scripts/benchmarks/kv_atomic_tls.py) runs all six
permutations of widths 1, 4 and 16 per profile and size, alternating
profile order. Every trial starts a private server and warms one TLS
session with one untimed write. Width 1 uses kv_put. Larger widths use
kv_put_many. Timing includes SDK encoding, loopback TLS and durable ACK,
excluding key generation, collection delay, startup and verification.
All 73,728 values matched after clean restarts. The Linux run also passed
five atomic-write and two Harbor policy tests before timing.
The separate [process-loss test](../../../tests/service.rs) kills the
server after a 64-key ACK on each profile. Physical power loss remains open.

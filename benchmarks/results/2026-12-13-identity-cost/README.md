# TLS identity cost on direct storage wake

Apple M6, macOS 27.0 arm64, loopback, Python 3.15.2 and OpenSSL 4.1.0.
The server is a local release build of dc6ed8e4 with server and packed-sql.
[Raw measurements and binary SHA-256](results.json) cover eight fresh
processes. Each profile runs P-256, ML-DSA-65, ML-DSA-65, P-256 with new
test roots and leaves. The server process stays running.

| Profile | Identity | SDK connect ms | First GET ms | Connect + GET ms | Second GET µs | Open RSS MiB | Peak footprint MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ordinary | P-256 | 3.18 | 8.47 | 10.84 | 202 | 6.77 | 2.77 |
| Ordinary | ML-DSA-65 | 3.73 | 8.93 | 11.96 | 199 | 6.72 | 2.98 |
| Economy | P-256 | 3.30 | 6.42 | 10.23 | 191 | 7.69 | 3.11 |
| Economy | ML-DSA-65 | 3.57 | 7.63 | 10.96 | 199 | 7.56 | 3.25 |

Each row pools 64 observations across two processes. Times and RSS are
medians. Total time uses each paired observation. Peak footprint is the
larger of the two Darwin lifetime physical footprint measurements before
shutdown. RSS includes shared resident pages and uses a different accounting
basis. No memory cap was applied.

An authenticated control session seeds one 64-byte value and polls for
closed storage after a 250 ms idle timeout. The timed path opens a fresh
Python SDK session including context setup, TCP and TLS, then reads the
value twice. Each run checks the full TLS 1.3 handshake, X25519MLKEM768,
TLS_AES_256_GCM_SHA384, server signature algorithm, both values and open
storage. The first GET includes storage reopen. Polls, result verification
and resource sampling are outside timed intervals.

The higher median connect cost with ML-DSA-65 includes SDK overhead.
Scheduling and storage wake vary across trials. Two processes per cell
cannot establish a general performance ranking. This exercise excludes
external issuers, management mTLS, Harbor worker startup, concurrent clients,
network latency and the Linux distribution.

From the repository root on macOS with Python 3.15 and OpenSSL 4 installed:

```sh
cargo build --release --locked --features server,packed-sql --bin emda-server
EMDA_SERVER=target/release/emda-server python3.15 -B scripts/benchmarks/tls_identity_cost.py --samples 32
```

# Mixed writes during process termination

[Driver](../../../scripts/benchmarks/kv_competitors/interrupt.py) on Atlas
using disposable Linux containers, two CPUs, 64 MiB, no swap, and a separate
Python 3.15 TLS client. The release build came from 8f87622c with
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
The development tree still reported 0.7.0. Use the revision and binary hash
to identify the build. The tagged 0.7.0 does not support conditional writes.

| Project | SIGTERM acknowledgements | SIGKILL acknowledgements | Unconfirmed attempts | Values outside the model |
|---|---:|---:|---:|---:|
| [Ordinary](ordinary.json) | 5037 | 5068 | 36 | 0 |
| [Economy](economy.json) | 4680 | 4853 | 36 | 0 |

Three writers per model independently modify three keys, three documents
and three SQL rows. Each writer sends one request at a time. A signal is sent
after every writer has received at least 200 successful replies. Recovery
checks every final value against its own last acknowledgement or the one
later request whose response was lost. The next cycle uses the recovered
state, including the actual bytes for conditional KV writes.

All 72 missing replies in the optimized runs left the last acknowledged
value visible. In the [economy debug pilot](debug-economy.json), one
unconfirmed value survived each SIGKILL. Never infer rollback from a
disconnect. No container was killed for lack of memory. Memory readings
are high-water marks as of the pre-signal sample. All graceful stops
exited successfully. This tests interrupted client traffic, without
controlling which syscall is active at termination. It cannot establish
power-loss safety or a history of every overwritten value.

Run each command on Linux with Docker and OpenSSL. The server uses an
isolated container network, fresh storage and generated test credentials.

```sh
python3 scripts/benchmarks/kv_competitors/interrupt.py target/release/emda-server ordinary
python3 scripts/benchmarks/kv_competitors/interrupt.py target/release/emda-server economy
```

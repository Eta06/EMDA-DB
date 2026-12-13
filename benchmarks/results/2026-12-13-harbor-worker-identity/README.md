# Worker TLS identity and the cost of a Harbor GET

The production ingress makes a fresh connection to the worker for each
request, even in a client session. This experiment varies the **worker**
leaf key and signature. Ingress always presents its own RSA-2048 leaf to
clients. Both legs retain the default hybrid key exchange, TLS 1.3 and
AES-256-GCM. No changes to worker lifetime, admission, credential checks,
resumption, routing or production configuration.

The test generates separate ephemeral self-signed leaves trusted directly
for loopback. It does not measure a deployed chain or CRL, change the
supported certificate policy or qualify end-to-end post-quantum identity.
For separate issuer, rotation and rejection tests see the
[identity pilot](../2026-12-13-tls-identity/README.md).

The original router (`mac`, `linux`) came from `0c6c51c1`. The candidate
(`macnd`, `nodelay`) enables `TCP_NODELAY` on the router's worker socket.
The two router versions ran sequentially on each host. Host load can
affect the comparison. Per-host server binaries were identical between
series. The full digests are in the JSON files.

## macOS arm64

Original router. One client on loopback with 128 warm keys. Medians over eight trials
per cell, 512 checked GETs per trial. A session here is between the SDK
and ingress. Each Harbor trial observed 512 relay accepts. The 49,152
timed results including the direct and single-connection controls all
matched.

| Worker leaf | Session through ingress, keys/s | Worker CPU µs/key | Ingress CPU µs/key | Request p99 µs |
|---|---:|---:|---:|---:|
| RSA-2048 | 1,482 | 319 | 100 | 802 |
| ECDSA P-256 | 3,224 | 75 | 127 | 385 |
| ML-DSA-65 | 2,735 | 133 | 124 | 507 |

Direct single-request worker CPU followed the same pattern at 316, 79
and 130 µs/key. Ingress CPU went up with both alternatives. Direct
persistent sessions also varied widely (21–48k keys/s) despite having no
timed handshakes. These short shared-machine trials include scheduling
and process effects. Treat the ratios as descriptive.

The candidate repeated all 49,152 checks successfully. Harbor session
throughput was 1,470, 3,216 and 2,730 keys/s respectively. All three
changes were under 1% on this host.

## Linux x86-64 behind systemd

Eight SDK clients on loopback through Harbor ingress, a Unix socket and
the Python TCP relay. Each worker had one CPU quota, 64 MiB memory.max
and no swap. After automatic shutdown and concurrent wake, each run
verified 4,099 keys once, then four more times in single, batch, batch,
single order. Each cell below is the median of four passes across two
runs. Percentiles are medians of per-pass request percentiles.

| Leaf | Router | Single keys/s | Worker µs CPU/key | p50 ms | p99 ms | Batch keys/s (up to 16) |
|---|---|---:|---:|---:|---:|---:|
| RSA-2048 | Original | 616 | 1,592 | 7.94 | 54.05 | 8,449 |
| RSA-2048 | NODELAY | 610 | 1,633 | 9.27 | 47.12 | 9,523 |
| P-256 | Original | 1,028 | 501 | 6.74 | 48.72 | 13,095 |
| P-256 | NODELAY | 1,054 | 500 | 7.44 | 12.45 | 15,947 |
| ML-DSA-65 | Original | 182 | 878 | 44.32 | 52.13 | 2,760 |
| ML-DSA-65 | NODELAY | 966 | 820 | 8.02 | 14.15 | 13,737 |

During the first original ML-DSA run, a live Linux TCP socket sample
(`ss -nti` filtered to the disposable worker port) showed 305 unsent
bytes, one unacknowledged segment and 40 ms since the last send.
This is consistent with a small write waiting for a delayed ACK. The
relay can send TLS records in separate writes. Disabling Nagle on its
worker socket lets subsequent small writes proceed immediately. No
packet trace was captured. Packet count and off-host network cost are
unmeasured.

All four ML-DSA single-key passes improved from 180–184 keys/s to
601–982 keys/s, a 5.3× ratio of medians. The change primarily reduced
waiting. RSA and P-256 single-key throughput changed by less than 3%,
and both saw higher median p50. The results do not predict a speedup
for every identity or network. Sessions still establish one worker TLS
connection per request. The earlier [larger workload](../2026-12-13-harbor-worker-limits/)
also published delta runs. This smaller workload tests transport and wake.

All twelve Linux runs passed. Each reported 8,198 acknowledged bulk
writes and 104 mixed writes, no unknown outcomes, no verification
errors or OOM, and eight successful wake requests with one observed
new worker. The highest worker peak was 5.30 MiB. The clients, ingress
and router ran outside worker accounting. All temporary labs were
removed after checking unit removal and image detachment.

## Reproduce

Build the `0c6c51c1` server with `cargo build --release --locked --features
server,packed-sql --bin emda-server --lib` and use the harnesses in this
report's commit. On each platform and router revision run six fresh processes in order
`rsa2048 p256 mldsa65 mldsa65 p256 rsa2048`. Supply the corresponding
label as `$identity`. The CLI must support each requested key. An error
generating a key fails the run. Save each JSON output as
`<mac|macnd|linux|nodelay>-<1..6>-<identity>.json`. Run `python3 summarize.py` from
this directory for the comparisons.

macOS used Python 3.15.2 and OpenSSL 4.1.0 on PATH.

```sh
python3.15 -B scripts/benchmarks/harbor_read_cost.py target/release/emda-server \
    --worker-identity "$identity" --count 512
```

Linux used the [worker limits setup](../2026-12-13-harbor-worker-limits/README.md)
including the pinned Rust build image and Python 3.15.3 with OpenSSL
3.5.10. This requires a disposable systemd host with loop mounts, cgroup
v2 and root. Each run installs a temporary unit, reloads the manager and
removes the unit at shutdown. Check the loop image is detached and the
unit removed before deleting each lab.

```sh
umask 077
lab=$(mktemp -d /var/tmp/emda-identity.XXXXXXXX)
python3.15 -B scripts/benchmarks/economy_harbor_acceptance.py \
    --binary "$PWD/target/release/emda-server" --sdk "$PWD/sdk/python" \
    --deploy "$PWD/deploy/harbor" --root "$lab" --auto-idle-seconds 5 \
    --keys 4099 --clients 8 --sessions --compare-reads 16 --worker-identity "$identity"
```

# Direct TLS identity pilot

On macOS arm64, the Python, Node and Rust clients each opened a session and received
an authenticated `project_status` response from a loopback EMDA server with
an ML-DSA-65 root and leaf. All three clients rejected an unrelated CA, an incorrect
DNS name and an expired leaf with the expected verification errors. The same
checks passed with ECDSA P-256. The Python session reported TLS 1.3,
X25519MLKEM768, TLS_AES_256_GCM_SHA384 and the selected identity's signature
algorithm. The Node and Rust probes check the operation and rejection codes.

[Captured output](probe.log) includes runtime versions and the server digest.
Temporary build paths and ephemeral ports were normalized. Server and SDK
sources at `f0f3a8a4`, local debug build with `server,packed-sql`.
The probe creates disposable keys and uses loopback only.

## Reproduce

Use Python 3.15 with the TLS group, cipher suite and signature inspection
APIs, an OpenSSL CLI supporting ML-DSA-65 and explicit X.509 validity dates,
and Node on PATH. The recorded run used Python 3.15.2 and OpenSSL 4.1.0,
plus Node 24.19.0 with OpenSSL 3.5.7.

```sh
cargo build --locked --features server,packed-sql --bin emda-server --example tls_identity_client
EMDA_SERVER="${CARGO_TARGET_DIR:-target}/debug/emda-server" \
  python3.15 -B scripts/benchmarks/tls_identity_pilot.py \
  --openssl /opt/homebrew/opt/openssl/bin/openssl --require-ml-dsa --node node \
  --rust-client "${CARGO_TARGET_DIR:-target}/debug/examples/tls_identity_client"
```

Keep all three checks enabled. The Node and Rust probes run only when
`--node` and `--rust-client` are supplied respectively.
Without `--require-ml-dsa` the probe allows documented capability failures
for exploratory runs. No production certificate settings change.

## Separate OpenSSL measurement

Two Python OpenSSL memory BIO peers with session tickets disabled exchanged
1,513 bytes client to server for each identity. Server to client was 1,929
bytes for ECDSA and 10,293 for ML-DSA-65 in this run. ECDSA signature size
varies. These are TLS handshake bytes with a locally trusted root and no
intermediate, measured independently of the EMDA sessions.

This leaves Harbor hops, management mTLS, deployed issuer
support, revocation, rotation, worker memory, wake time, actual network
traffic and release builds unqualified. No system-wide security claim follows.

## Harbor follow-up

[Loopback results](harbor.log) use the same build command and client flags
above with `--harbor` appended to the pilot command. The server and clients
were built from `f03f831d`. The log records the executable digest.
The pilot starts real ingress and economy worker processes with independent
temporary roots and leaves for each hop. The Unix socket relay uses the
Harbor relay function and a fixed loopback port for each worker lifetime.

For each identity family, the Python SDK wrote and read a random marker
through ingress. Node and Rust completed authenticated status requests.
All three clients rejected an incorrect name, unrelated root and expired
ingress leaf. The expired ingress trial made no upstream connection.
Python reported the negotiated parameters on the client-facing connection.
The worker used its configured server identity and the default hybrid
policy. The probe does not capture the upstream negotiated parameters.

For each of three worker cases (wrong root in route, wrong name in route,
expired worker leaf), the relay connected to the worker and the authenticated
client received `unavailable` on a write. Ingress hides the specific upstream
TLS error. A separate direct connection confirmed expiry. Restoring the valid
leaf and restarting the worker preserved the original marker, checked both
directly and through a fresh ingress route. These are controlled restarts.
Systemd wake, live rotation, revocation, management mTLS, production issuers
and release binaries remain outside this run.

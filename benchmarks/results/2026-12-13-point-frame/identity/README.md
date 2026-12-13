# ML-DSA-65 private chains on the point-frame build

The server builds match the SHA-256 values of the candidate arms in the
[point-read comparison](../README.md) at 2f63683d. Both use disposable
loopback listeners. These are development builds before the release freeze.

## Management gateway

The [macOS arm64](manager-mac.log) and [Linux x86-64](manager-linux.log)
runs rotated the management server and client trust roots independently
using private three-level chains. The client checked the TLS group,
cipher, both signatures and an authenticated key-management operation.
A key issued before rotation survived the restart and the new client
revoked it. Invalid client CA files and mismatched server keys failed
reload with both previous policies retained. Broken server intermediates
could still load and caused fresh client verification failures. Old
client trust stopped authorizing new connections at retirement. One
already admitted connection completed a request under the old policy.

## Client coverage

The [Mac](clients-mac.log) and [Linux](clients-linux.log) probes use the
Python SDK for all phases, including the Harbor worker rotation behind
ingress. The Node SDK and Rust remote client separately open fresh
sessions against direct and ingress listeners. Each must read the exact
random marker with old, overlap, retained and new trust where applicable.
The probes require specific certificate failures with premature new-only
trust, missing or unrelated intermediates, a lookalike intermediate with
the wrong key and retired old-only trust. Each helper must report its
expected outcome for the requested stage. Only Python inspects the full
negotiated chain and maintains a session across the switch.

## Reproduction

From the repository root on macOS with Python 3.15 and OpenSSL 4.1.0,
set `EMDA_SERVER` to the built server and `NODE` to the Node executable.

```sh
cargo build --locked --features remote-client --example tls_identity_client
python3.15 -B -m unittest scripts.tests.test_tls_chain_rotation scripts.tests.test_tls_management_rotation
python3.15 -B scripts/benchmarks/tls_chain_rotation.py --node "$NODE" --rust-client target/debug/examples/tls_identity_client
python3.15 -B scripts/benchmarks/tls_management_rotation.py
```

On Linux, use the disposable [comparison lab](../run-linux.sh) after
the build, with the updated probes, helper sources and `sdk/node` in
`point/`. Place the Linux x86-64 Node executable from
`nodejs-wheel-binaries==24.19.0` at `node` beside `point/`. Run
[client-linux.sh](client-linux.sh) and [management.sh](management.sh)
from that directory. The helper build uses the lab's populated Cargo
cache. The isolated containers have no external network.

This does not establish public issuer compatibility, continuous
availability, revocation during rollover, CA expiry handling,
compromise recovery or qualification of the signed release.

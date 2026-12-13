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

## Management gateway follow-up

[Management results](management.log) are the management lines from the
combined pilot above with both `--harbor` and `--management` enabled.
The local debug binary digest matches the Harbor follow-up. Use Python
3.15 with OpenSSL 4.1.0 for the recorded TLS alert names.

A Python TLS client used an independent client CA and a clientAuth leaf.
The real `key-api-tls` process required a management account token in
addition to the certificate. The pilot checked both signature algorithms
on each successful exchange. Both ECDSA P-256 and ML-DSA-65 negotiated
TLS 1.3, X25519MLKEM768 and TLS_AES_256_GCM_SHA384.

For each identity family, the gateway rejected a missing client certificate,
an unrelated issuer, an expired client leaf, X25519 alone and an AES-128-only
cipher offer with the expected TLS alerts. A bad token, access to an
ungranted project and an attempt to grant write access from a read-only
management grant all failed without changing the data-key policy.

A second live process served the project. The manager issued a read key,
rotated it and revoked it. The pilot observed each change through the data
service with 100 ms policy polling, allowing up to five seconds for read
probes. A refused write left the marker absent. Management account rotation
and revocation then took effect on new connections without restarting the
gateway. No mutation was retried.

These checks use ephemeral local issuers and local tokens. They do not
exercise certificate revocation, in-place certificate replacement, an
external identity provider or federated token signatures. The gateway
test client uses Python's TLS API directly.

## Management client certificate revocation

[Follow-up output](revocation.log) uses the same combined pilot command
with a rebuilt local server and `--management`. The ephemeral operator CA
issues two different client keys. The second credential first lists the
project on a gateway without a CRL. With a current issuer-signed DER CRL
listing that serial, the gateway rejects it with a certificate-revoked
alert. The first credential from the same issuer retains access and
completes the data-key lifecycle. Both ECDSA P-256 and ML-DSA-65 passed.

The first credential also fails to connect under a stale list, an altered
signature and a list from a different issuer. Each case starts a new
gateway. No hot reload, server-certificate revocation, network CRL fetch,
or protection against replay of an older still-valid list is implied.

## Management trust reload

[Live reload results](reload.log) come from the combined local pilot with
`--management --harbor`. Both ECDSA and ML-DSA gateways accepted two client
credentials issued by the same CA before the serial was listed. After SIGHUP,
the gateway rejected the revoked credential and still served its sibling.
Removing the CRL field from the on-disk JSON before signaling did not
disable the configured check.

On the same listener, a mismatched key and then an invalid DER file
triggered reload failure. The old identity still served requests and the
revoked credential remained blocked. Loading a complete replacement server
identity, client CA and matching CRL succeeded. The pilot checked the new
trust pair and rejection in both directions under retired trust. The Rust
service regression also holds an admitted connection across a successful
swap and verifies the peer leaf on a subsequent connection.

This covers the management listener on local debug builds. The earlier
restart-only measurements above remain historical. Live reload does not
guarantee that a syntactically valid CRL will pass issuer and expiry checks
at handshake time.

## Python server certificate revocation

The Python SDK ran 40 direct connection checks against a macOS arm64
debug build of 9afa370f with server and packed-sql enabled. Server SHA-256
was `3e7f3cc7d5dc83815d172986175e88d999b25658c956c4c46d9f04d81d880467`.
Python 3.15.2 used OpenSSL 4.1.0. Each row below ran for both ECDSA P-256
and ML-DSA-65 with a single request and a fresh session. Both leaves
shared an issuer and hostname. Success required authenticated
`project_status` returning open storage. Rejections required the exact
OpenSSL verification code in the connection error.

| Issuer CRL | Sibling leaf | Leaf listed in current CRL |
|---|---|---|
| Missing | 3 | 3 |
| Expired | 12 | 12 |
| Damaged signature | 8 | 8 |
| Valid before revocation | open | open |
| Current | open | 23 |

The pre-revocation control shows why operators must distribute the latest
bundle and retire clients holding old trust data. This run covers fresh
connections to the direct server only. It does not exercise automatic
distribution, rollback prevention or termination of active connections.

Run from the repository root with the Python SDK from this revision.

```sh
EMDA_SERVER="${CARGO_TARGET_DIR:-target}/debug/emda-server" python3.15 -B \
  scripts/benchmarks/tls_identity_pilot.py --management --harbor --require-ml-dsa
```

## Node server certificate revocation

The [macOS arm64](mac-server-crl.log) and [Linux x86-64](linux-server-crl.log)
excerpts record 40 Node and 40 Python checks per platform. Each result
line covers both a single request and a fresh session. Both SDKs used
this revision. The Mac ran the debug server described above. Linux ran
the [published 0.9.0 server](../2026-12-13-09-shipped) on Atlas with
the release workflow's isolated Python image, 2 CPUs, 512 MiB, no swap
and no external network. Both used Node 24.19.0. The Linux Node executable
had SHA-256 `bc17c508ffeed0ec622934f9b7fa72f8e78da65350e63c3eceb56fa688aa5e12`.

For both ECDSA P-256 and ML-DSA-65, Node accepted both leaves with
the earlier signed list. With the current list alongside an unrelated
issuer's list, only the sibling could read status. The listed leaf
returned `CERT_REVOKED`. The unrelated list alone returned
`UNABLE_TO_GET_CRL`, the expired list `CRL_HAS_EXPIRED`, and the
damaged list `CRL_SIGNATURE_FAILURE`. All refusals required a
`ConnectError` with the expected cause code.

Repeat the command above with `--node node` and Node on PATH. Linux
also used `--openssl /usr/bin/openssl`. The updated release Docker
block passed separately on Atlas including the eight-tenant Harbor
transfer drill. Rerun on the next release artifact in GitHub Actions.
These checks use direct connections and a root issuing leaves without
intermediates. They do not test list distribution or revocation on
the ingress-to-worker connection.

## Rust client and Harbor worker revocation

These [macOS arm64](mac-worker-crl.log) and [Linux x86-64](linux-worker-crl.log)
excerpts exercise the code in this revision. Both servers still report
0.9.0. The Mac used a debug build and Atlas used a local release build.
These binaries include changes since the public 0.9.0 release.

Each platform ran 40 direct connection checks per SDK with a server leaf
issued directly by a root. Each excerpt line for a list covers a new
request and a new session. Python and Node repeated the controls above.
Rust required the following outcomes for both ECDSA P-256 and ML-DSA-65.

| DER list | Sibling | Listed leaf |
|---|---|---|
| Before revocation | Authenticated status | Authenticated status |
| Current | Authenticated status | Revoked |
| Wrong issuer | Unknown status | Unknown status |
| Expired | Expired list | Expired list |
| Damaged signature | Bad list signature | Bad list signature |

Rust also refused empty and malformed DER at construction. Each handshake
failure had to match the expected rustls error inside a connection error.
For static Harbor routes, the probe used a separate issuer at ingress.
With the current list it read the marker from the sibling and refused a
write to the revoked leaf. The same revoked leaf served a read with the
pre-revocation list. Wrong issuer, expired and damaged lists refused writes.
The probe required a worker connection, an unavailable response and the
original marker after restart. Harbor does not expose the TLS reason to
the caller.

For a live KV group, two old and two replacement workers ran on loopback.
The probe waited for repeated contacts with the first replacement worker
while its CRL was expired. The original manifest and value stayed active.
With current lists, ingress published the replacement including both CRL
paths and read a new write through the new layout after an ingress restart.
This used an isolated activation receipt fixture and fresh data on the
replacement. It tests routing and trust, without migrating any keys.
Unit tests cover explicit null, mixed shard settings and removal on reload.

The [0.8.0](matrix-0.8.0.log) and [0.9.0](matrix-0.9.0.log) macOS
compatibility runs used the existing configurations without worker CRLs.
Each checked current and historical Python and Node SDKs with both worker
versions directly and via both ingress versions. Each also exercised
old-reader reopen after upgrade and reclaim, and preserved-generation
rollback. Old binaries reject the new configuration field.

To reproduce from the checkout, use a Python 3.15 runtime supporting hybrid
TLS, Node 24.19.0 and OpenSSL with ML-DSA support. On Linux replace the
Homebrew OpenSSL default with `--openssl /usr/bin/openssl`.

```sh
cargo build --locked --features server,packed-sql --bin emda-server --example tls_identity_client
dir="${CARGO_TARGET_DIR:-target}/debug"
EMDA_SERVER="$dir/emda-server" python3.15 -B scripts/benchmarks/tls_identity_pilot.py \
  --node node --rust-client "$dir/examples/tls_identity_client" \
  --management --harbor --worker-crl --require-ml-dsa
```

The release job builds the server and Rust probe separately and checks
the unpacked server. Repeat on the signed candidate. This test does not
qualify live list distribution, intermediate revocation, existing sessions,
the independent router health probe or external proxies.

Atlas used the release Docker test block with networking disabled,
2 CPUs, 512 MiB and no swap. The input was the build output directly.
The block also exercised the eight-tenant transfer drill. The Rust
probe SHA-256 was
`ab00db3712cbf9c0100e8b24cacd9bfbd312c9484a9ec9bdd5643897dd0d356b`
on Linux and
`3fe5e0cdf1130d31f9908d62a16e383948d15dc041d48ed0488450ca6113ceb6`
on macOS. The server digests and runtime versions are in the excerpts.

## Harbor router readiness

The [Linux probe log](linux-router-crl.log) pairs each readiness decision
with direct Python request and session checks against the released 0.9.0
x86-64 server. The router and Python SDK are from this checkout.
For each of ECDSA P-256 and ML-DSA-65, two workers shared an issuer.
The original CRL allowed both. After atomic replacement, the current CRL
allowed the sibling and rejected the listed leaf. Missing, expired and
damaged lists prevented readiness for both leaves. The same callbacks
survived bundle replacement. Six of 20 decisions allowed readiness.
A second callback with the volume limit reduced by one byte refused all
20 attempts, including the six otherwise valid connections.

Run from the checkout on Linux with an absolute path to the unpacked
server in EMDA_SERVER and SCRATCH set to an empty private directory on ext4.
The test used a disposable bind mount on a different device from the
container overlay. It exercises the production settings parser and
readiness callback over loopback. It does not test systemd activation,
physical volume isolation, relayed traffic or revalidation of cached routes.

```sh
set -eu
volume=$(mktemp -d "$SCRATCH/volume.XXXXXXXX")
docker run --pull=never --rm --network=none --cpus=2 --memory=512m --memory-swap=512m \
 -e MALLOC_ARENA_MAX=2 -v "$EMDA_SERVER:/server:ro" -v "$volume:/data/server-crl" \
 -v "$PWD/scripts:/repo/scripts:ro" -v "$PWD/sdk/python:/repo/sdk/python:ro" \
 -v "$PWD/deploy/harbor:/repo/deploy/harbor:ro" -w /repo \
 python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
 sh -ec 'chmod 700 /data
 EMDA_SERVER=/server python -B scripts/benchmarks/tls_identity_pilot.py --openssl /usr/bin/openssl --router-volume /data/server-crl --require-ml-dsa'
```

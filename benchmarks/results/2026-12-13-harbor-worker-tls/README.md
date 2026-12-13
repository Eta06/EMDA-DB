# Harbor worker connection on the published Linux 0.9.0 build

The updated release probe captured the negotiated TLS parameters at a
one-shot Python test worker. The real Harbor ingress connected through its
normal route. The test worker checked a read request including its project
and credential, then returned a fresh random challenge. The SDK received
the exact challenge through the ingress.

The [loopback log](probe-linux.log) shows TLS 1.3, X25519MLKEM768 and
TLS_AES_256_GCM_SHA384 for both ECDSA P-256 and ML-DSA-65. Separate
restricted workers rejected handshakes with only classical key agreement
or only AES-128. A real economy worker retained its marker across restart
and route recovery. That worker did not supply the handshake telemetry.
All issuers were local fixtures. This does not cover production proxies,
public CAs or server-certificate revocation.

The [0.9.0 archive](../2026-12-13-09-shipped) matched SHA-256
`c21be91bf1ee379a6e5c6b906cccbeeb3dbd4ee42ee14010ca44e32370f09a53`.
The executable digest appears in the log. The harness used d7b2b288
plus this probe change. Run with the unpacked binary in an isolated lab
on Linux x86-64. The Docker image must already be available.

```sh
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
  -e MALLOC_ARENA_MAX=2 -v "$EMDA_SERVER:/repo/server:ro" \
  -v "$PWD/scripts:/repo/scripts:ro" -v "$PWD/sdk/python:/repo/sdk/python:ro" \
  -v "$PWD/deploy/harbor:/repo/deploy/harbor:ro" -w /repo \
  python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
  sh -ec 'EMDA_SERVER=/repo/server python -B scripts/benchmarks/tls_identity_pilot.py --openssl /usr/bin/openssl --management --harbor --require-ml-dsa'
```

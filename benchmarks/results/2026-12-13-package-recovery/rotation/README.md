# Private ML-DSA-65 chain rotation

The [Linux package](../README.md) and the arm64 macOS build from
`2ba662ff` passed the [live probe](../../../../scripts/benchmarks/tls_chain_rotation.py)
and all 12 focused tests. The [Linux](linux-rotation.log) and
[Mac](mac-rotation.log) logs include binary hashes and library versions.

Run [rotation.sh](rotation.sh) in a checkout with the unpacked Linux
package under `package/`. It uses a read-only mount and loopback only.
On macOS set `EMDA_SERVER` to the server executable and run:

```sh
python3.15 -B -m unittest scripts.tests.test_tls_chain_rotation
python3.15 -B scripts/benchmarks/tls_chain_rotation.py --openssl /opt/homebrew/bin/openssl
```

The Python client checked fresh authenticated reads, exact presented
and verified chains, root overlap and retirement, the existing session
and downgrade refusals on the direct listener and Harbor ingress.
A mismatched private key left the previous identity serving. Each broken
intermediate case loaded successfully but clients rejected it until
repair. Use the [offline preflight](../../../../docs/SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
before replacing either file.

The Harbor worker kept a fixed identity behind a local relay. These tests
exclude worker trust replacement, systemd, management, revoked or expired
intermediates, deployed issuers and other SDKs. The Linux probe shared
the host with an endurance run. No timing conclusions are drawn.

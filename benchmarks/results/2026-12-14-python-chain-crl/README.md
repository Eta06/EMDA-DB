# Python chain revocation on direct and Harbor connections

[51 TLS tests passed](mac.log) on macOS arm64 with Python 3.15.2,
OpenSSL 4.1.0 and a local debug server with SHA-256
`6d660363a54a683e013b8c1ddda79f9ad84037f984212de5107d0421efe40ade`.
Run `EMDA_SERVER=/absolute/path/to/emda-server python3.15 -B -W error -m scripts.check_packaged_tls`
at the repository root. The release workflow runs this suite against
the extracted Linux server and refuses skipped tests.

The [new test](../../../scripts/tests/test_tls_chain_rotation.py)
uses a disposable ML-DSA-65 root, intermediate and leaf. On both direct
and ingress connections a client wrote a random marker and a fresh
session verified the chain and read the marker. Leaf-only mode also
read it with just the intermediate's list. Chain mode required each of
the following OpenSSL errors on new sessions and one-shot writes.

| Fault | Verification code |
|---|---:|
| Revoked intermediate or leaf | 23 |
| Expired root or intermediate CRL | 12 |
| Missing root or intermediate CRL | 3 |

Every list replacement used the same trust path. After repair the marker
still matched. One-shot calls used fresh clients with the chain flag alone
and with both flags. Session checks reused the client and opened a fresh
connection after each replacement.

The readiness policy forwarding and older SDK refusal tests used a mock
client. This run used loopback, a local relay and private test issuers.
It does not cover production distribution of revocation lists, the Rust
worker verifier, existing connections, or the signed candidate.

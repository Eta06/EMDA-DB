# Staged listener paths and CRL publication

The [Linux](linux.log) and [macOS](mac.log) mandatory suites each passed
49 tests without skips. On the parent revision 4b193bd2, adding the new
tests alone reproduced four false successes for the listener chain and
a successful ECDSA CRL publication after replacing a revoked listener
with its unrevoked sibling between checks.

The staged listener now requires an ordered match between the presented
and selected path, allowing omission of the final trust anchor. The
ML-DSA fixtures cover an extra certificate, a duplicate, reversed issuer
order and a missing intermediate supplied by the client. The CRL publisher
reuses one loaded server context for the two handshakes. After replacing
both paths the tests still require refusal, no verified fingerprint and
no published file for ECDSA P-256 and ML-DSA-65.

Run `shasum -a 256 -c benchmarks/results/2026-12-13-listener-chain/scripts.sha256`
from the source checkout. On macOS arm64 the command was
`EMDA_SERVER=/path/to/server python3.15 -B -W error -m scripts.check_packaged_tls`
with Python 3.15.2, OpenSSL 4.1.0 and the 4b193bd2 release build
`6176ec0209e54c2f6912781ceeefa65c71fef684bb013d2d871c316ed3d55ff4`.
For Atlas Linux x86-64, copy scripts, sdk/python and deploy/harbor to a
private directory with the [7d16ac5f development executable](../2026-12-13-pinned-linux/)
named server. Run [run.sh](run.sh) there. That older executable also
passed live direct, Harbor and management rotation on loopback.

This is an operator check. The files can change after verification.
The live rotation probes still record acceptance of expired configured
roots on some Rust paths. Neither binary is a signed candidate.

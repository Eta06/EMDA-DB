# Expired issuer and rotation rehearsal on Linux

On Atlas x86-64 the unsigned [development build](../2026-12-13-linux-route-cost/BUILD-INFO.json)
from b8d2927c (server SHA-256
`f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a`)
ran with scripts and clients from 5532d4ac. All [42 focused tests](tests.log)
and both [live probes](rotation.log) passed in a network-isolated container.
The probes deliberately check for the observed trust-anchor differences.

| Verifier | Expired intermediate | Expired configured root with same key |
|---|---|---|
| Python and Node clients, direct and through ingress | Refused | Refused |
| Rust client, direct and through ingress | Refused | Accepted |
| Ingress verifying worker | Refused | Accepted reads and writes |
| Python management client verifying gateway | Refused | Refused |
| Gateway verifying management client | Refused | Accepted authenticated list |

Removing trust explicitly and probing new connections matters. Expiry of a
configured CA is insufficient to retire it across these paths. See the
[operator checks](../../../docs/SELF_HOSTED_SERVER.md#live-listener-certificate-rotation).
These are loopback ML-DSA-65 chains with disposable keys, with no external
issuer or production trust files. No claim about a signed candidate,
concurrent rotation, or independent review follows from this run.

To repeat, put the unpacked package under package/ and the Linux Node
24.19.0 executable at node in a private directory. Extract Cargo.toml,
Cargo.lock, src, examples, scripts, sdk/python, sdk/node, deploy/harbor
and tests/fixtures from 5532d4ac into rotation/. Run [rotation.sh](rotation.sh)
with both pinned Docker images cached. It checks server and Node digests,
builds the Rust debug helper from locked dependencies, then disables external
networking for tests. Keep stdout and the unittest summary from stderr.

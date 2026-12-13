# CRL publication and consumer reload

The [Linux run](linux.log) used the unsigned development package from
[2ba662ff](../2026-12-13-package-recovery/) inside the pinned Python
container from the release workflow with no external network. The
[macOS run](macos.log) used an arm64 release build from 2f63683d.
Each used the checkout's Python SDK, a fixed worker, ephemeral loopback
ports and disposable issuers. The logs identify the executables by digest.

From the repository root with Python 3.15 and an ML-DSA-capable OpenSSL:

```sh
EMDA_SERVER=/absolute/path/to/emda-server python3.15 -B -W error -m unittest -v \
  scripts.tests.test_crl_rollout scripts.tests.test_publish_crl
```

Both runs passed 14 tests with no skips. For P-256 and ML-DSA-65, the
publisher rejected an older still-valid list and preserved the current
Python PEM bundle and Harbor DER file. A fresh Python client and a new
session from an existing client refused the revoked leaf with verification
code 23. Recreate clients for one-shot requests since those use a cached
TLS context. The running ingress could still read after file replacement.
After restarting ingress a write returned `unavailable`. Reopening the
same economy store with the unrevoked sibling recovered the original marker
both directly and through ingress. A separate P-256 management gateway
accepted both clients before SIGHUP and only the sibling afterward.

This covers local file replacement, direct Python trust, one fixed Harbor
route and one management gateway. The tests use private issuers. They do
not establish coordinated fleet rollout, revocation of existing sessions,
rollback protection against replacing local state outside the tool, or
results for the final signed candidate.

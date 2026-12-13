# Linux package rehearsal at 7d16ac5f

This unsigned development build still reports 0.9.0. Identify it by
[revision](revision), [archive digest](pins) and [binary digest](BUILD-INFO.json).
The executable matched the [c07758c6 rehearsal](../2026-12-13-installed-upgrade/).
The archive changed. Two successive packaging passes on the same Linux build
produced identical bytes. The archive passed verification with and without
Cargo metadata on Linux and macOS. On macOS regenerate the locked Linux
metadata locally so paths to crate licenses resolve. The [OSV query](dependencies.json)
returned no matches for 206 packages at the recorded time.

* Both published baselines passed SIGKILL recovery, encrypted restore,
  Python, Node and Rust compatibility, old-reader reopen and rollback.
  The older macOS arm64 server from c07758c6 and this Linux x86-64 server
  exchanged four archive members each way with six negative checks per restore.
* [Installed server](sdks.log) passed two scope tests, 52 Python and
  25 Node tests and eight tenant transfers. Under [pressure](pressure.json)
  192 requests were acknowledged and 144 returned busy, all on the
  deliberately overloaded tenant. Both stalled readers recovered.
* [TLS and observer log](tls.log) records 48 mandatory TLS tests and 37
  capture, evidence and observer tests. Chain rotation ran on direct TLS,
  both Harbor legs and management mTLS. The probes explicitly expect the
  [expired root discrepancy](../../../docs/CRYPTO_QUALIFICATION.md#open-trust-anchor-decision).
  The Rust client, worker-facing ingress and management client verifier
  accepted expired trust anchors. Replacing the worker CA still needs an
  ingress restart. Passing these tests does not close the security review.

## Replay

From this directory run the following with Python assertions enabled.

```sh
set -eu
sha256sum -c checks
tmp=$(mktemp -d)
cp *.json *.log revision epoch "$tmp/"
cp ../2026-12-13-installed-upgrade/check.py "$tmp/"
python3 "$tmp/check.py"
```

For live reproduction follow the [previous commands](../2026-12-13-installed-upgrade/README.md#reproduction-and-limits)
with this revision, epoch and pins. Include deploy/harbor. After the SDK
checks run [tls.sh](tls.sh) in the same disposable lab. Its pinned Python
container uses loopback only. Keep all test keys out of the evidence.
This run used containers on one Linux host. Physical power loss, signed
provenance, production fencing and clean host installs remain open.

# Harbor worker certificate revocation through an intermediate

The [packaged TLS suite](../../../scripts/check_packaged_tls.py) includes
two live tests for the ingress-to-worker leg. Both use private ML-DSA-65
chains and fresh loopback connections. The worker and ingress have separate
identities. The tested [sources](SHA256SUMS) accompany this report.

- **Static route.** The leaf-only control and a valid two-list route read
  a random marker. Revoking either the leaf or intermediate, expiring
  either list or altering the root-signed list's signature resulted in
  `unavailable` for both reads and writes. Each refusal required exactly
  one worker connection. A direct read after each pair verified unchanged
  bytes. Restoring the valid pair and restarting ingress restored reads.
  An issuer list by itself, two lists from the same issuer and a PEM
  certificate in place of the second DER list all prevented startup.
- **KV group.** With a current leaf list and expired intermediate status,
  the two-shard candidate failed repeated probes. The persisted active
  layout and old marker remained unchanged. A current root-signed list
  allowed activation. The saved manifest retained both paths for each
  shard and the new marker survived ingress restart.
- **Compatibility.** The identity pilot separately exercised the original
  single-list worker and layout paths with P-256 and ML-DSA-65.

## Reproduction

Check out the commit containing this report. Use an isolated Linux x86-64
source export with Cargo.toml, Cargo.lock, src, tests/fixtures, examples,
scripts, sdk/python and deploy/harbor. From its root, with the pinned images
cached, run the accompanying [build.sh](build.sh) and [run.sh](run.sh).
The latter disables external networking and caps the test container at
512 MiB. The executable is an unsigned development build.

On macOS arm64, build with `cargo build --locked --features server --bin emda-server`
and `CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0`. Set EMDA_SERVER to that
debug build. Run the two Python commands from run.sh with Python 3.15 and
the Homebrew OpenSSL executable. [TLS suite](mac.log) and
[legacy pilot](mac-legacy.log) used Python 3.15.2 and OpenSSL 4.1.0.
The local executable path in the pilot log is shortened.

## Limits

These trials cover a configured root, one intermediate and a leaf. They
do not qualify deployed issuers, operator distribution, rollback prevention,
existing sessions, remote Rust SDK clients or the final signed release.
The status of a trust anchor itself is an operator decision. The operator
must remove a retired root and reload trust as documented for each service.

## Results

All 53 tests passed on each host without skips. Both legacy pilots passed
for both algorithms. The [Linux log](linux.log) records Python 3.15.3 and
OpenSSL 3.5.10. The macOS run also passed all 78 server unit tests and
the two ingress cases in `cargo test --features server --test service ingress`.
Server SHA-256 digests follow in Linux release and macOS debug order.

```
8ef4f0e34df9ac51d87d39377dff16d0a6351afbc6966991386b53144a495748
b5886b710517b1ede745c3774d6c9b99a2ab89ae83ff24ebc569791ade8a6501
```

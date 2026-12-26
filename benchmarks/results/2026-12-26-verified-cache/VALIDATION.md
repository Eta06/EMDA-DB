# Validation of the verified block cache

[Performance results](README.md) · [Per-target Rust counts](rust-suites.csv) · [Reproduction](METHOD.md)

The measurements compare `ffd23484` with the cache in `cfd5fd81`.
The final source check at `a884c003` also includes a compaction reporting
fix and new tests. No release, signing or hardware qualification decision
depends on these development builds.

## Storage engine

Both ARM64 hosts used Rust 1.100.0 with incremental builds and debug
symbols disabled. The main command was
`cargo test --offline --locked --all-features --lib --tests --no-fail-fast`,
with four test threads in the Linux guest and six on macOS.

| Build and scope | Passed | Failed | Ignored |
| --- | ---: | ---: | ---: |
| Linux, final engine sources, 166 executables | 2,323 | 0 | 4 |
| macOS, working tree with the selected cache before the handoff fix, 166 executables | 2,190 | 0 | 2 |
| macOS, final cache, checkpoint view and online checkpoint unit tests | 91 | 0 | 0 |

The last row overlaps the full macOS run. It includes the ninth cache
test added afterward. Linux inputs matched SHA-256s of 623 checked-in
files before and after testing. The four Linux diagnostics passed
separately. Three ran against disposable container tmpfs mounts of 8, 32
and 80 MiB for space and inode exhaustion. The fourth compared nine
reopens after process kills. Its Linux copy now retains the V3 extended
attributes. On macOS the spill exhaustion test and paired reopen diagnostic
remained ignored.

- [Recovery](../../../tests/checkpoint_delta_kill.rs) exercised a complete
  pending batch after a selected delta and a witness older than the selected
  run. Linux covered V2 and V3. macOS covered V2.
- The [reserve test](../../../src/checkpoint_store/delta_quota/tests.rs)
  failed in two of 20 baseline attempts. Pausing a staged three-run
  merge before publication lets eight writers exercise the reservation
  without relying on a periodic worker's schedule. All 50 Linux repeats
  passed, including quota refusal, reclaim and acknowledged-value checks.
- The [handoff test](../../../src/checkpoint_store/online/tests.rs)
  reproduced a reporting race. One append after publication raised
  the reported length to 12,462 from the actual 12,418 bytes at handoff.
  The report and disk accounting now use the same private log length.
  The test caps concurrent iterations to keep replay framing within the
  fixture's space savings. All 50 final Linux repeats passed.
- All 83 checked-in regression inputs ran across six targets with the
  selected cache. This fixed replay excludes new mutations and sanitizer
  coverage. Neither process termination nor filesystem errors test real
  power loss.

Stable rustfmt and Clippy passed with all targets and features and
warnings denied for Clippy. [The feature matrix](../../../scripts/check_feature_matrix.sh)
passed all ten configurations with Rust 1.85.0 for the library and server
and stable Rust for the consumer.

## Client and packaging checks

The macOS debug server with the handoff fix had SHA-256
`2519c11c05a6bf1a49788c87aac4cac9ee8cb242f5f78f0c1baf2c4af0ab2300`.
It passed 73 Python SDK tests, 31 Node SDK tests and five checkout Lens
bridge tests. Of those, 33 exercised this server over loopback TLS.

An early Python run lost a reply after the test left a session idle during
setup on separate connections. Adding 1.35 seconds to setup reproduced
this for SQL and KV in both profiles. The [grant tests](../../../sdk/python/test_harbor_grants.py)
now perform durable setup outside the idle session. Both delayed cases
and eight repeats of the two-test module passed before the full Python
rerun. Server and client timeouts are unchanged.

Python and Node clients installed from fresh packages wrote and read each
other's binary and empty values in both profiles over TLS. The checks
covered single operations, ordered batches with missing and repeated keys,
and reads after a clean restart. The wheel and npm tarball had SHA-256s
`a29f62bd7499e854d6be74760de94a11fa4b2107888fdb0e516e74821554790d`
and `07892e4212b5a4a993b97d4bf6baeacaa3494d863f1c1ee9e78a4e0f44a2d1c7`.

[Harbor Web](../../../apps/harbor/ACCESSIBILITY.md) passed 26 offline
scenarios per browser from the extracted ZIP and eight live tests per
browser against the server above. Chrome, Firefox and WebKit ran locally.
In a clean source archive, offline `npm ci` and `npm run build` with
Node 24.24.0 reproduced the Deno-built assets and ZIP byte for byte.
All 13 schema and nine packaging tests passed. The installed SDK and
Harbor checks used disposable data.

The relocated [universal Lens package](../../../apps/lens/test_app.sh)
used the same debug server. Its five bridge tests, four runtime checks,
two offscreen accessibility checks and 26 offline distribution checks
passed. The linker warned about missing Command Line Tools search paths.
Both slices linked. Only the ARM64 slice ran. The Intel slice was checked
statically. Interactive screen readers, Developer ID and notarization
remain outside this run.

## Reproduction smoke test

A separate macOS run built both revisions from Git archives with offline
Cargo and a fresh 500,000-key fixture. One ABBA cycle matched all 36
cache phase schemas and counters. The 24 reader runs used 257 reads per
reader and matched the expected hits, samples and working sets. A longer
fixture path added 56 bytes at open to both builds. The measured 88-byte
difference was unchanged. The smoke timings are excluded from the tables.

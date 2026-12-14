# Linux package inventory and registry review

The [report](dependencies.json) covers 214 distinct public package versions
at 03:44 UTC on 2026-12-14. OSV returned zero matches. The 97 root Cargo
and 52 fuzz Cargo entries overlap, giving 99 crates.io coordinates. The
remaining 115 are npm packages in Harbor's lock, including 15 in shipped
notices. The inventory before binding and the online report after removing
the archive and advisory sections matched exactly.

The verified archive lists 67 normal and build crates, up from 59 in
[the preceding review](../2026-12-13-dependencies/). The additions are
base64ct, const-oid, der, der_derive, flagset, spki, syn 2.0.119 and
x509-cert. Every packaged coordinate matched the resolved Linux graph.
The report also records each crate's lockfile checksum and license label.

## Scope and reproduction

This was a local unsigned packaging rehearsal. The package input checkout
was `d0eae661a45071a13a313120b80bef5b6c0db9b7`. Its Rust sources, manifest
and lock matched `1a484b43`, the revision used to build the Linux executable
in the [recovery rehearsal](../2026-12-14-wide-recovery/). The report's
commit describes the packaging checkout. The version label v0.9.0 matches
Cargo.toml and does not identify the published v0.9.0 archive.

On macOS arm64 with Cargo 1.100.0 (3acc79c0c) and Python 3.15.2,
use the [review commands](../../../docs/RC_CHECKLIST.md#dependency-review)
on the above source checkout with the two Python scripts from this
report's revision. Build the archive with the Linux executable, filtered
metadata, checkout commit and Git commit timestamp. Use the same inputs
for the bound review. Compare hashes and package sets separately from
the time-dependent advisory response.

These checks cover declared registry versions. They do not inspect native
vendored sources, toolchains, external runtimes or deployed systems.
License labels require separate review. Repeat on the actual candidate
and verify its provenance before relying on its artifact digests.

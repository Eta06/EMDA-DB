# Pre-freeze dependency review

[Inventory and advisory results](dependencies.json) from clean
`ea5e4920cfee04ee2cf1d13d17dd8072c6fffd4a`, macOS arm64, Python 3.15.2
and Cargo 1.100.0 (3acc79c0c), using the
[release review commands](../../../docs/RC_CHECKLIST.md#dependency-review)
with Python 3.15. The Linux graph targets x86_64-unknown-linux-gnu with
server and packed-sql. The inventory matched an offline run byte for byte
after JSON decoding and removal of the time-dependent OSV section.

On 2026-12-13 at 16:11 UTC, the [OSV batch query](https://google.github.io/osv.dev/post-v1-querybatch/)
returned zero matches for 206 distinct ecosystem, name and version tuples.
This observation is time-dependent and covers only the queried registry
versions. Recheck on the exact candidate.

| Scope | Distinct package versions |
|---|---:|
| Root Cargo.lock, including development packages | 89 |
| Linux normal and build dependency graph | 59 |
| Fuzz Cargo.lock | 52 |
| Unique crates.io union | 91 |
| Harbor npm lock, including nested bundles and optional targets | 115 |
| Harbor packages named in shipped notices | 15 |

Scopes overlap. The Linux subset follows the packager's graph walk.
Harbor notice membership comes from the shipped license file. Neither
subset proves which functions an executable contains. Local workspace
packages, historical benchmark lockfiles and dependencies outside the
three active locks are excluded. No conclusion follows for vendored C
sources, host packages, build toolchains, GitHub Actions, external Python
or OpenSSL installations, or application security. The report does not
replace independent review, license review or checks of signed artifacts.

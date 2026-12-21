# EMDA-DB server builds for testing

An archive contains one native server, its license and notices, build metadata
and checksums. The target in the filename must match the host. The build
workflow runs each server on its own architecture before uploading it.

| Host | Rust target | Native test runner |
| --- | --- | --- |
| Linux x86-64 | `x86_64-unknown-linux-gnu` | Ubuntu 24.04 |
| Linux ARM64 | `aarch64-unknown-linux-gnu` | Ubuntu 24.04 ARM |
| Mac with Apple silicon | `aarch64-apple-darwin` | macOS 15 ARM64 |
| Intel Mac | `x86_64-apple-darwin` | macOS 15 Intel |

Linux builds use glibc. Confirm the target distribution before deploying,
especially on older Raspberry Pi OS installations. The published Linux
x86-64 archive uses the separate release workflow. A development artifact
has no release tag. Apple's Developer ID and notarization checks are
separate from GitHub provenance. The Mac test builds do not carry Developer ID.

## Check a development build

Download the artifact for your host from the platform workflow. Check the
workflow, repository and source commit against a trusted reference. Extract
its outer ZIP in a new private directory. In that directory run the following
commands with a trusted archive. Checksums alone cannot authenticate a download.

```sh
set -eu
shasum -a 256 -c SHA256SUMS
set -- emda-db-*.tar.gz
test "$#" -eq 1
tar -xzf "$1"
cd "${1%.tar.gz}"
shasum -a 256 -c SHA256SUMS
./bin/emda-server --version
```

On Linux you can use `sha256sum` in place of `shasum -a 256`.
Read docs/SELF_HOSTED_SERVER.md in the matching checkout to create a
project and configure TLS. Keep test data separate from production.
Only Linux supports the systemd and LUKS2 deployment procedures.

## Other products

The embedded Rust library currently requires Unix. Python and Node clients
are distributed as runtime packages. They require a compatible TLS runtime.
Harbor Web opens offline in a browser. The live operator needs a separately
configured local process. Lens uses macOS AppKit and SwiftUI. The Windows
server and a native Linux or Windows Lens application are unsupported.

The [Desktop and web workflow](https://github.com/Eta06/EMDA-DB/actions/workflows/apps.yml)
produces two more test downloads on successful main builds.

* **Harbor-Web-and-SDKs** contains the [offline web app](../apps/harbor/README.md),
  a Python 3.15+ wheel and a Node package. Extract the Harbor ZIP before opening
  `index.html`. The ZIP does not start a live operator or database.
* **Lens-universal-local** contains the [Mac app](../apps/lens/README.md)
  for Intel and Apple silicon in one ZIP. It requires macOS 14 or newer and
  an external Python 3.15 runtime with hybrid TLS support. The local signature
  is ad hoc. Gatekeeper may block downloaded copies.

Verify the SHA256SUMS file inside each download directory before extraction
of the inner packages. These builds do not publish to GitHub Releases, npm
or PyPI.

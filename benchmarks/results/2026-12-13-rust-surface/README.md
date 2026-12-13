# Rust consumer surface before the 1.0 freeze

The [comparison](report.txt) of v0.9.0 (`dc6ed8e4`) and `2d89c7ac`
found five added methods and no removals or changed signatures in the
rendered declarations and implementation headers. Both revisions built
offline for all ten feature sets on macOS arm64 and [Linux x86-64](linux.txt). The Cargo feature
declarations are identical.

| Available with | New methods |
| --- | --- |
| All configurations | `Store::get_many_bounded`, `CheckpointStore::get_many_bounded` |
| `remote-client` including `server` | `Client::kv_get_many`, `Session::kv_get_many`, `Client::with_server_crl` |

The [collector](compare.py) reads item declarations and code headers
from Rust 1.100.x HTML. It keeps the relative item path, enclosing
implementation header, normalized signature and link titles. Counts
include repeated headers. The hashes cover sorted records with
multiplicities. Both standard blanket implementations and generated
auto-trait headers such as Send and Sync contribute. The final lines
list each changed entry and the configurations where it changed.

This screen excludes module indexes, redirect pages, doc-hidden items
and configurations for other targets. It cannot guarantee compatibility
of type inference, behavior, compiler versions or every re-export.
The Rustdoc HTML parser is version-specific. Keep downstream compilation,
Linux checks and packaged upgrade and rollback tests in the release review.

## Reproduce

From the checkout with both commits and dependencies cached, use an
empty scratch directory. The label HEAD in the generated directory
always refers to the revision specified here.

```sh
set -eu
out=$PWD/benchmarks/results/2026-12-13-rust-surface
lab=$(mktemp -d)
mkdir "$lab/v0.9.0" "$lab/HEAD"
git archive dc6ed8e403da002dd173d1ae54f40aa174f5e7d4 Cargo.toml Cargo.lock src examples | tar -xf - -C "$lab/v0.9.0"
git archive 2d89c7ac06406542f53b96776e58a745b7eff40c Cargo.toml Cargo.lock src examples | tar -xf - -C "$lab/HEAD"
cd "$lab"
cargo +stable --version
rustdoc +stable --version
sh "$out/generate.sh"
python3.15 -B "$out/compare.py" > actual.txt
diff -u "$out/report.txt" actual.txt
```

The recorded tools were Cargo 1.100.0 (3acc79c0c), Rustdoc 1.100.0
(0ef1bc386) and Python 3.15.2.

## Linux replay

The five additions matched the macOS diff exactly. The default Linux
build rendered one additional header compared with macOS at `2d89c7ac`,
`Store::open_preallocated`. It was already present on Linux at v0.9.0.
Compare each platform against its own baseline.

Atlas ran the two revisions in the same Linux x86-64 Docker container.
The base image was
`rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
The explicit stable override installed Cargo 1.100.1 and Rustdoc 1.100.1
(20ddd0171) inside the container. Use that stable toolchain when
replaying the Linux comparison. In a fresh copy of the workspace above,
populate the private cache before generating offline.

```sh
(cd HEAD && cargo +stable fetch --locked --target x86_64-unknown-linux-gnu)
sh "$out/generate.sh"
python3 -B "$out/compare.py" > actual.txt
diff -u "$out/linux.txt" actual.txt
```

## Downstream use

From the repository root with the extended consumer test, run the following
with Rust 1.100.0. The test suite includes the v0.9 exhaustive matches and
struct literals. The remote method signature checks require no sockets.
Live interoperability is tested separately by the package upgrade and TLS
drills.

```sh
cargo test --offline --locked --test public_consumer
cargo test --offline --locked --all-features --test public_consumer
```


On macOS arm64 and Linux x86-64, three default tests and seven
all-feature tests passed on each platform with the same extended
`tests/public_consumer.rs` (SHA-256
`8d6a35722245a529d596e0e3df2b6888bbca715cc2dcde1bb485a26caeab1a97`).
On macOS, `bash scripts/check_feature_matrix.sh 1.85.0` passed all ten
combinations using Rust 1.85.0 for the library and binaries and stable
for the downstream tests. All-feature Clippy for that test target
passed with warnings denied.

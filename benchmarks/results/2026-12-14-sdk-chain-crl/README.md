# SDK certificate revocation across a three-level chain

Pre-freeze run on 2026-12-14. The source is 34c6843a plus the changes
identified by [SHA256SUMS](SHA256SUMS), relative to the repository root.
The test uses disposable ML-DSA-65 hierarchies on loopback. The word
`old` in the receipts identifies the valid hierarchy before root rotation.

The [macOS rotation run](mac-rotation.log) exercised Rust and Node 24.19.0
directly and through Harbor ingress. For each endpoint each client tried
eight configurations through both one-shot requests and fresh sessions.
Current lists allowed access. Revoked leaves, revoked intermediates,
expired lists at either level and a damaged root-issued signature failed.
Rust replaced each required list in turn with an unrelated list. Node
omitted each list in turn. The Rust helper also rejects malformed,
oversized and same-issuer inputs at construction.

The [macOS TLS suite](mac.log) passed 54 tests. The [single-list probe](mac-legacy.log)
also passed. The arm64 debug server SHA-256 was
`e65d5c44c437facc04314baa9a59214a509dfa069060d53dc7b65a02722071ac`
and the Rust client example SHA-256 was
`a0f98942dfb48a7883371ef93895377d355b96d6c78fe9d6fb867ac23b06a28a`.
Local server paths were shortened in the two probe logs.

The [Linux release build](linux.log) passed the same 54 tests, both Rust
chain checks and the single-list probe. The log begins with the server
and client SHA-256 digests. Node ran only on macOS.

## Reproduction

Run from a disposable source checkout. On Linux x86-64 use Docker with
the images pinned in the scripts already present. The runtime container
has no external network and a 512 MiB memory limit.

```sh
e=benchmarks/results/2026-12-14-sdk-chain-crl
sha256sum -c "$e/SHA256SUMS"
sh "$e/build.sh"
sh "$e/run.sh"
```

On macOS with Python 3.15.2 and OpenSSL 4.1.0 use the following commands.
The recorded build disabled debug symbols and incremental compilation.

```sh
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
cargo build --locked --features server --bin emda-server --example tls_identity_client
export EMDA_SERVER="$PWD/target/debug/emda-server"
helper=target/debug/examples/tls_identity_client
python3.15 -B -W error -m scripts.check_packaged_tls
python3.15 -B scripts/benchmarks/tls_chain_rotation.py --openssl /opt/homebrew/bin/openssl --node "$(node -p process.execPath)" --rust-client "$helper"
python3.15 -B scripts/benchmarks/tls_identity_pilot.py --openssl /opt/homebrew/bin/openssl --harbor --worker-crl --require-ml-dsa --rust-client "$helper"
```

These checks cover new connections. They do not terminate existing sessions,
distribute lists, prevent rollback to older valid lists or qualify production
identities. Repeat on the final signed package with operator-issued chains.

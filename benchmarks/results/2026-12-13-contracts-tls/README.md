# Pre-freeze TLS and restore checks

macOS arm64, 3ce170a6fedc7175b7422274409a0d692b94a78f, debug build.
Concurrent edits in the protocol test module did not change the server code.
The server SHA-256 was `9dbd7fbe17b30bc1dc5814993769165b8994407704a5f854b9571379cabf77ee`.
The Rust client SHA-256 was `d6ddc6acce8dec2190ef03ed7dc3bdf0f5def1c330ef6369aaa7dc28de9eb3bd`.

- [Loopback TLS](tls.log) passed with both ECDSA P-256 and ML-DSA-65.
  The run included direct Python, Node and Rust clients, management mTLS,
  Harbor ingress and worker revocation. The temporary server path was removed.
- [Archive creation](create.json) and [verification](verify.json) on
  the same host preserved both projects and all four archive hashes.
  All six authentication failures left the destination unpublished.
- [Rust test summaries](tests.log) show 36 service and 11 backup tests passed.

These checks used temporary identities and local storage. They leave
signed Linux artifacts, external trust chains, LUKS2 and independent review open.

## Reproduction

Use a fresh private temporary directory for the archives and key. The TLS
log identifies the runtimes. Put Node 24 and OpenSSL 4 on PATH.

```sh
set -eu
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
export CARGO_INCREMENTAL=0 CARGO_PROFILE_TEST_DEBUG=0 CARGO_PROFILE_DEV_DEBUG=0
cargo build --locked --features server,packed-sql --bin emda-server --example tls_identity_client
bin="${CARGO_TARGET_DIR:-target}/debug"
export EMDA_SERVER="$bin/emda-server"
python3.15 -B scripts/benchmarks/tls_identity_pilot.py --openssl "$(command -v openssl)" \
  --management --harbor --require-ml-dsa --node node \
  --rust-client "$bin/examples/tls_identity_client" --worker-crl
for phase in create verify; do
  python3.15 -B scripts/cross_host_restore.py "$phase" "$EMDA_SERVER" "$scratch/archives" "$scratch/key"
done
cargo test --locked --features server,packed-sql --test service --test encrypted_backup --test encrypted_v08_fixture
```

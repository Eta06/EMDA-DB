set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
 -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 "$rust" \
 cargo build --locked --release --features server,packed-sql -j2 --example kv_upgrade_client --example tls_identity_client
sha256sum target/release/examples/kv_upgrade_client target/release/examples/tls_identity_client

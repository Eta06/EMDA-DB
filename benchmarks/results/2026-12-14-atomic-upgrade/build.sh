set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
 -v "$PWD:/work" -w /work -e CARGO_INCREMENTAL=0 "$rust" sh -ec '
rustc -V; python3 -V
cargo build --locked --release --features server,packed-sql -j2 --bin emda-server --example kv_upgrade_client --example tls_identity_client
cargo metadata --locked --format-version 1 --features server,packed-sql --filter-platform x86_64-unknown-linux-gnu > metadata.json
set -- --tag v0.9.0 --commit "$(cat revision)" --source-date-epoch "$(cat epoch)"
for out in first second; do
  python3 -B scripts/package_linux_release.py build "$@" --binary target/release/emda-server --cargo-metadata metadata.json --output "$out"
  python3 -B scripts/package_linux_release.py verify "$@" --directory "$out" --cargo-metadata metadata.json
  python3 -B scripts/package_linux_release.py verify "$@" --directory "$out"
done
cmp first/*.tar.gz second/*.tar.gz
cmp first/SHA256SUMS second/SHA256SUMS
sha256sum target/release/emda-server target/release/examples/kv_upgrade_client target/release/examples/tls_identity_client first/*.tar.gz
cp first/*.tar.gz candidate.tar.gz'

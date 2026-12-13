set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --network none --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:$PWD" -w "$PWD/point" -e CARGO_TARGET_DIR="$PWD/target" -e CARGO_INCREMENTAL=0 -e CARGO_HOME="$PWD/cargo" "$rust" \
  sh -ec 'git apply ../probe.patch; cargo build --release --locked --offline --features server,packed-sql --bin emda-server -j2'
sha256sum target/release/emda-server

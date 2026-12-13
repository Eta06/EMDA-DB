set -eu
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:/lab" -w /lab -e CARGO_INCREMENTAL=0 "$image" \
  cargo build --locked --release --features server,packed-sql --bin emda-server -j2
sha256sum src/bin/emda_server/project.rs target/release/emda-server

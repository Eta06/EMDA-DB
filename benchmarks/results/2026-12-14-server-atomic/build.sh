set -eu
docker run --rm --pull=never --cpus=3 --memory=3200m --memory-swap=3200m -v "$PWD:/work" -w /work -e CARGO_INCREMENTAL=0 -e CARGO_HOME=/work/.cargo-cache rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 sh -ec 'cargo build --locked --release --features server,packed-sql -j3 --bin emda-server; sha256sum target/release/emda-server'

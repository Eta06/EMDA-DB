set -eu
python3 -B instrument.py
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 \
  rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 \
  cargo build -j2 --locked --release --features server,packed-sql --bin emda-server
cp target/release/emda-server probe
sha256sum probe src/bin/emda_server/main.rs Cargo.lock

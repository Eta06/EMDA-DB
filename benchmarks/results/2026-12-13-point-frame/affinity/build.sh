set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
mkdir source
for arm in before after; do
  tar xf "$arm.tar" -C source
  touch source/src/bin/emda_server/project.rs source/src/bin/emda_server/protocol.rs
  docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
    -v "$PWD:/lab" -w /lab/source -e CARGO_HOME=/lab/cargo -e CARGO_TARGET_DIR=/lab/target \
    -e CARGO_INCREMENTAL=0 "$rust" cargo build --release --locked --features server,packed-sql --bin emda-server -j2
  cp target/release/emda-server "$arm"
done
sha256sum before after source/sdk/python/emda_db.py
! cmp -s before after

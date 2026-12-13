set -eu
for arm in base buffer; do
  (cd "$arm" && docker run --rm --pull=never --cpus=3 --memory=3000m --memory-swap=3000m \
    -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 \
    rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 \
    cargo build --locked --release --features server,packed-sql -j3 --bin emda-server \
    >build.log 2>&1 && cp target/release/emda-server "../$arm-server") &
done
wait
sha256sum base-server buffer-server >servers.sha256
cat servers.sha256

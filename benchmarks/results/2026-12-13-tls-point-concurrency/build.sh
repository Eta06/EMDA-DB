set -eu
test ! -e A && test ! -e B || { echo "Expected a fresh build directory" >&2; exit 1; }
cmp -s src/checkpoint_store.rs new.rs && exit 1
cp src/checkpoint_store.rs old.rs
trap 'mv old.rs src/checkpoint_store.rs' EXIT
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2400m --memory-swap=2400m \
 -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 "$image" sh -ec '
 cargo build --release --locked --features server,packed-sql --bin emda-server --example economy_index_bench -j2
 cp target/release/emda-server seed
 cp target/release/examples/economy_index_bench prepare
 sha256sum seed prepare
 cargo build --release --locked --features server,packed-sql --bin emda-server -j2
 cp target/release/emda-server A
 sha256sum A
 cp new.rs src/checkpoint_store.rs
 cargo build --release --locked --features server,packed-sql --bin emda-server -j2
 cp target/release/emda-server B
 sha256sum B'
if cmp -s A B; then echo "Identical builds" >&2; exit 1; fi

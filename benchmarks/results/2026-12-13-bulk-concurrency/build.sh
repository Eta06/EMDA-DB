set -eu
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2200m --memory-swap=2200m \
 -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 "$image" sh -ec '
 cargo build --release --locked --example economy_index_bench -j2
 cp target/release/examples/economy_index_bench "$1"
 sha256sum "$1"' sh "$1"

set -eu
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
    -v "$PWD:/lab" -w /lab -e CARGO_INCREMENTAL=0 "$image" sh -ec '
    cargo build --locked --release --example probe --example economy_index_bench -j2
    cp target/release/examples/probe base
    cp target/release/examples/economy_index_bench prepare
    cp candidate.rs src/checkpoint_store/delta_store.rs
    cargo build --locked --offline --release --example probe -j2
    cp target/release/examples/probe new
    sha256sum base new prepare'

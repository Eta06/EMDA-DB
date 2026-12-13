set -eu
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=4096m --memory-swap=4096m \
 -v "$PWD:/lab" -w /lab -e CARGO_INCREMENTAL=0 -e CARGO_PROFILE_TEST_DEBUG=0 -e CARGO_PROFILE_DEV_DEBUG=0 "$image" sh -ec '
 rustc -V
 cargo test --locked --lib -j1 -- bulk_ inline_values log::tests
 cargo test --locked --test bulk_read --test scan --test key_scan -j1
 rustup component add clippy
 cargo clippy --locked --lib --tests -j1 -- -D warnings'

set -eu
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2400m --memory-swap=2400m \
 -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 "$image" sh -ec '
 cargo build --release --locked --features server,packed-sql --bin emda-server --lib -j2
 cp target/release/emda-server seed
 cp Cargo.toml /tmp/original.toml
 trap "cp /tmp/original.toml Cargo.toml" EXIT
 printf "\n[[bin]]\nname = \"fixture-prepare\"\npath = \"prepare.rs\"\n" >> Cargo.toml
 cargo build --release --locked --features server,packed-sql --bin fixture-prepare -j2
 cp target/release/fixture-prepare prepare
 sha256sum seed prepare'

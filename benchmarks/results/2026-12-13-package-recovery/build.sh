set -eu
read -r commit epoch <source
image=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:$PWD" -w "$PWD" -e CARGO_INCREMENTAL=0 -e CARGO_HOME="$PWD/cargo" "$image" sh -ec '
  rustc -V
  cargo build -j2 --locked --release --features server,packed-sql --bin emda-server
  cargo metadata --locked --format-version 1 --features server,packed-sql --filter-platform x86_64-unknown-linux-gnu >metadata.json'
package() {
  python3 -B scripts/package_linux_release.py "$@" --tag v0.9.0 --commit "$commit" --source-date-epoch "$epoch"
}
package build --binary target/release/emda-server --cargo-metadata metadata.json --output package
package verify --directory package
(cd package && sha256sum -c SHA256SUMS && tar xzf *.tar.gz && cd emda-db-*/ && sha256sum -c SHA256SUMS)
cmp target/release/emda-server package/emda-db-*/bin/emda-server
sha256sum package/*.tar.gz package/emda-db-*/bin/emda-server

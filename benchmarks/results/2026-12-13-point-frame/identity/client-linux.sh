set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
echo "7f2f00a34545c2b520f2f693eab31a0357db8951a6756848067fd4b0bb547565  node" | sha256sum -c -
echo "8f11224eed14d7e6099d596bc528563dd95f7c6666abbf335b2467e5fd4d88b2  target/release/emda-server" | sha256sum -c -
docker run --rm --network none --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:$PWD" -w "$PWD/point" -e CARGO_TARGET_DIR="$PWD/target" -e CARGO_INCREMENTAL=0 -e CARGO_HOME="$PWD/cargo" "$rust" \
  cargo build --release --locked --offline --features server,packed-sql --example tls_identity_client -j2
sha256sum target/release/examples/tls_identity_client
docker run --rm --network none --pull=never --cpus=2 --memory=384m --memory-swap=384m \
  -v "$PWD:/lab:ro" -w /lab/point -e EMDA_SERVER=/lab/target/release/emda-server "$py" \
  python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl --node /lab/node --rust-client /lab/target/release/examples/tls_identity_client

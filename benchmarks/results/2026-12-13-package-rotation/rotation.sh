set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
server=package/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server
echo "f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a  $server" | sha256sum -c -
echo "7f2f00a34545c2b520f2f693eab31a0357db8951a6756848067fd4b0bb547565  node" | sha256sum -c -
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m -v "$PWD/rotation:/repo" -w /repo -e CARGO_INCREMENTAL=0 -e CARGO_PROFILE_DEV_DEBUG=0 "$rust" cargo build --locked --features remote-client --example tls_identity_client -j2
sha256sum rotation/target/debug/examples/tls_identity_client
docker run --rm --network none --pull=never --cpus=2 --memory=512m --memory-swap=512m -v "$PWD/rotation:/repo:ro" -v "$PWD/$server:/server:ro" -v "$PWD/node:/node:ro" -w /repo -e EMDA_SERVER=/server "$py" sh -ec '
python -V; openssl version
python -B -W error -m unittest scripts.tests.test_publish_crl scripts.tests.test_tls_chain_rotation scripts.tests.test_tls_management_rotation
python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl --node /node --rust-client /repo/target/debug/examples/tls_identity_client
python -B scripts/benchmarks/tls_management_rotation.py --openssl /usr/bin/openssl'

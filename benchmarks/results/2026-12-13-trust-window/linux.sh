set -eu
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m -v "$PWD:/work" -w /work -e CARGO_INCREMENTAL=0 -e CARGO_PROFILE_DEV_DEBUG=0 rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 sh -ec 'cargo build --locked --features server,packed-sql -j2 --bin emda-server --example tls_identity_client; sha256sum target/debug/emda-server target/debug/examples/tls_identity_client node'
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m -v "$PWD:/lab:ro" -w /lab -e EMDA_SERVER=/lab/target/debug/emda-server python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d sh -ec '
python -V; openssl version
python -B -W error -m scripts.check_packaged_tls
python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl --node /lab/node --rust-client /lab/target/debug/examples/tls_identity_client
python -B scripts/benchmarks/tls_management_rotation.py --openssl /usr/bin/openssl
python -B scripts/benchmarks/tls_identity_pilot.py --openssl /usr/bin/openssl --management --harbor --require-ml-dsa --node /lab/node --rust-client /lab/target/debug/examples/tls_identity_client --worker-crl'

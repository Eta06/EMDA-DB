set -eu
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
    -v "$PWD:/lab:ro" -w /lab python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d sh -ec '
    . /lab/install.sh
    python -B -W error -m scripts.check_packaged_tls
    probe=/lab/target/release/examples/tls_identity_client
    python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl --node /lab/node --rust-client "$probe"
    python -B scripts/benchmarks/tls_management_rotation.py --openssl /usr/bin/openssl
    python -B scripts/benchmarks/tls_identity_pilot.py --openssl /usr/bin/openssl --management --harbor --require-ml-dsa --node /lab/node --rust-client "$probe" --worker-crl'

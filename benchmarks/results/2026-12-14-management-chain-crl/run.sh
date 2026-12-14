set -eu
sha256sum -c inputs.sha256
sha256sum target/release/emda-server target/release/examples/tls_identity_client node
docker run --rm --pull=never --network=none --cpus=2 --memory=512m --memory-swap=512m \
  -e MALLOC_ARENA_MAX=2 -e EMDA_SERVER=/server -v "$PWD/target/release/emda-server:/server:ro" \
  -v "$PWD/scripts:/repo/scripts:ro" -v "$PWD/target/release/examples/tls_identity_client:/rust-client:ro" \
  -v "$PWD/node:/node:ro" -v "$PWD/sdk:/repo/sdk:ro" -v "$PWD/deploy/harbor:/repo/deploy/harbor:ro" -w /repo \
  python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
  sh -ec '
    python -B -W error -m scripts.check_packaged_tls
    python -B scripts/benchmarks/tls_management_rotation.py --openssl /usr/bin/openssl
    python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl --node /node --rust-client /rust-client
    cat /sys/fs/cgroup/memory.events
  '

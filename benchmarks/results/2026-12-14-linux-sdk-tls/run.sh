set -eu
docker run --rm --pull=never --network=none --cpus=2 --memory=512m --memory-swap=512m \
  -e MALLOC_ARENA_MAX=2 -e EMDA_SERVER=/server -v "$PWD/unpack/bin/emda-server:/server:ro" \
  -v "$PWD/scripts:/repo/scripts:ro" -v "$PWD/target/release/examples/tls_identity_client:/rust-client:ro" \
  -v "$PWD/node:/node:ro" -v "$PWD/sdk/node:/repo/sdk/node:ro" \
  -v "$PWD/sdk/python:/repo/sdk/python:ro" -v "$PWD/deploy/harbor:/repo/deploy/harbor:ro" -w /repo \
  python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
  sh -ec '
    python -B -c "import ssl, sys; print(sys.version, ssl.OPENSSL_VERSION)"
    /server --version
    python -B scripts/benchmarks/tls_identity_pilot.py --openssl /usr/bin/openssl --management --harbor --require-ml-dsa --node /node --rust-client /rust-client --worker-crl
    python -B -W error -m scripts.check_packaged_tls
    python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl --node /node --rust-client /rust-client
    python -B scripts/benchmarks/tls_management_rotation.py --openssl /usr/bin/openssl
    python -B scripts/harbor_transfer_drill.py /server --tenants 8
    export PATH="/:$PATH"
    (cd sdk/node && /node --test test.mjs test_kv_keys.mjs test_kv_put_many.mjs test_partition_reads.mjs)
    python -B -m scripts.check_packaged_sdk
    python -B -m unittest -v scripts.tests.test_sdk_api_contract scripts.tests.test_sdk_frame_parity scripts.tests.test_sdk_wire_compat scripts.tests.test_node_consumer
    for phase in create verify; do
      python -B scripts/cross_host_restore.py "$phase" /server /tmp/archives /tmp/archive-key
    done
    cat /sys/fs/cgroup/memory.events
  '

set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
server=package/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server
run() {
    docker run --rm --network none --pull=never --cpus=2 --memory=256m --memory-swap=256m \
        -v "$PWD:/lab:ro" -w /lab -e EMDA_SERVER="/lab/$server" "$py" python -B "$@"
}
run scripts/benchmarks/tls_management_cost.py --openssl /usr/bin/openssl --samples 16 > gateway.json
run scripts/benchmarks/tls_route_cost.py --openssl /usr/bin/openssl --samples 16 > routes.json
run -m unittest -v scripts.tests.test_tls_chain_rotation scripts.tests.test_tls_management_rotation \
    scripts.tests.test_publish_crl scripts.tests.test_crl_rollout > checks.log 2>&1
run scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl > chain.log
run scripts/benchmarks/tls_management_rotation.py --openssl /usr/bin/openssl > management.log
sha256sum gateway.json routes.json checks.log chain.log management.log

set -eu
echo '731a279791b5058a9863d3dea7b8a37030f37992253993a92addbbf4a6bb5fb2  candidate.tar.gz' | sha256sum -c -
mkdir package
tar xzf candidate.tar.gz -C package --strip-components=1
(cd package && sha256sum -c SHA256SUMS >/dev/null)
echo 'fa9b728bb9b28f228c15f32c3913d9132743b86c696f7c0e4b5b0118819f6498  package/bin/emda-server' | sha256sum -c -
sha256sum scripts/benchmarks/tls_route_cost.py scripts/benchmarks/tls_management_cost.py sdk/python/emda_db.py deploy/harbor/route.py > sources
run() {
    docker run --rm --network none --pull=never --cpus=2 --memory=256m --memory-swap=256m \
        -v "$PWD:/lab:ro" -w /lab -e EMDA_SERVER=/lab/package/bin/emda-server \
        python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
        python -B -W error "$@" --openssl /usr/bin/openssl --samples 16
}
run scripts/benchmarks/tls_route_cost.py --restart-worker > restart.json
run scripts/benchmarks/tls_management_cost.py > gateway.json
run scripts/benchmarks/tls_route_cost.py > routes.json
sha256sum restart.json gateway.json routes.json sources > SHA256SUMS
docker run --rm --network none --pull=never --cpus=2 --memory=256m --memory-swap=256m \
    -v "$PWD:/lab:ro" -w /lab -e EMDA_SERVER=/lab/package/bin/emda-server \
    python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
    python -B -W error cold.py > cold.json
sha256sum cold.json >> SHA256SUMS

set -eu
sha256sum server
docker run --rm --network none --pull=never --cpus=2 --memory=512m --memory-swap=512m -v "$PWD:/lab:ro" -w /lab -e EMDA_SERVER=/lab/server python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d sh -ec '
python -V; openssl version
python -B -W error -m scripts.check_packaged_tls
python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl
python -B scripts/benchmarks/tls_management_rotation.py --openssl /usr/bin/openssl'

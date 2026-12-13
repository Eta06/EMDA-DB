set -eu
image=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
docker run --rm --network none --pull=never --cpus=1 --memory=256m --memory-swap=256m \
 -v "$PWD:/lab:ro" -w /lab -e EMDA_SERVER=/lab/package/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server \
 "$image" sh -ec '
  python -B -m unittest scripts.tests.test_tls_chain_rotation
  python -B scripts/benchmarks/tls_chain_rotation.py --openssl /usr/bin/openssl'

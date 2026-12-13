set -eu
sha256sum target/release/emda-server
docker run --rm --network none --pull=never --cpus=2 --memory=512m --memory-swap=512m \
  -v "$PWD:/work:ro" -w /work -e EMDA_SERVER=/work/target/release/emda-server \
  python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
  sh -ec '
    python -B -c "import ssl,sys;print(sys.version,ssl.OPENSSL_VERSION)"
    python -B -W error -m scripts.check_packaged_tls
    python -B scripts/benchmarks/tls_identity_pilot.py --openssl /usr/bin/openssl --harbor --worker-crl --require-ml-dsa
  '

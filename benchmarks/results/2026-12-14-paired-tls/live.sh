set -eu
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
    -v "$PWD:/work:ro" -w /work/sdk/python -e SSL_CERT_FILE=/nonexistent.pem \
    -e EMDA_SERVER=/work/target/release/emda-server \
    python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
    python -B -m unittest

set -eu
docker run --rm --network none --pull=never --cpus=2 --memory=512m --memory-swap=512m \
    -v "$PWD:/work:ro" -v "$PWD/candidate.py:/work/sdk/python/emda_db.py:ro" \
    -v "$PWD/test_kv_put_many.py:/work/sdk/python/test_kv_put_many.py:ro" -w /work/sdk/python -e SSL_CERT_FILE=/nonexistent.pem \
    -e EMDA_SERVER=/work/target/release/emda-server \
    python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d python -B -m unittest

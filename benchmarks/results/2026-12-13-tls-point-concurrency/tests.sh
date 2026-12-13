set -eu
image=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
for arm in A B; do
  echo "Testing $arm"
  docker run --rm --network none --pull=never --cpus=2 --memory=256m --memory-swap=256m \
    -v "$PWD/$arm:/server:ro" -v "$PWD/test_conditional_kv.py:/test/test_conditional_kv.py:ro" \
    -v "$PWD/sdk/python/emda_db.py:/test/emda_db.py:ro" -e EMDA_SERVER=/server \
    -w /test "$image" python -B -m unittest -v test_conditional_kv
done

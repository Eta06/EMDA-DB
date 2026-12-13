set -eu
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m -v "$PWD:/work:ro" -v "$PWD/scratch:/scratch" -e TMPDIR=/scratch -e EMDA_SERVER=/work/target/release/emda-server -w /work python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d sh -ec '
(cd sdk/python; python -B -m unittest -v test_atomic_kv test_harbor_grants >&2)
python -B -m scripts.benchmarks.kv_atomic_tls "$EMDA_SERVER"'

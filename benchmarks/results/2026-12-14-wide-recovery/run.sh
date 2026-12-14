set -eu
sha256sum target/release/emda-server scripts/tests/test_wide_kv_recovery.py
uname -rm
tmp=$(mktemp -d "$PWD/wide.XXXXXXXX")
trap 'rmdir "$tmp"' EXIT
docker run --network=none --rm --pull=never --memory=512m --memory-swap=512m --cpus=2 \
    -v "$PWD:/work:ro" -v "$tmp:/scratch" -w /work -e TMPDIR=/scratch \
    -e EMDA_SERVER=/work/target/release/emda-server \
    python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
    sh -ec '
        python --version
        openssl version
        for trial in 1 2 3 4 5 6 7 8 9 10; do
            echo "Trial $trial"
            python -B -m unittest -v scripts.tests.test_wide_kv_recovery
        done
    '

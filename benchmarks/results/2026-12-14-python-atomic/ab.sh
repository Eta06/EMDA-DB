set -eu
mkdir scratch
docker run --rm --network none --pull=never --cpus=2 --memory=512m --memory-swap=512m \
    -v "$PWD:/work:ro" -v "$PWD/scratch:/scratch" -w /work -e TMPDIR=/scratch \
    python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
    python -B compare.py target/release/emda-server sdk/python/emda_db.py candidate.py

set -eu
mkdir scratch
docker run --rm --network none --pull=never --cpuset-cpus=2,3 --cpus=2 --memory=64m --memory-swap=64m \
    -v "$PWD:/work:ro" -v "$PWD/scratch:/scratch" -w /work -e TMPDIR=/scratch \
    python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
    python -B compare.py target/release/emda-server target/release/emda-server

set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
docker run --rm --network none --pull=never --cpus=2 --memory=256m --memory-swap=256m \
    -v "$PWD:/lab:ro" -w /lab/point "$py" python -B /lab/paired.py /lab/target/release/emda-server > paired.jsonl
sha256sum paired.jsonl

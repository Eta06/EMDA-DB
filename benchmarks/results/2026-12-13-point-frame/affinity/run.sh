set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
docker run --rm --network none --pull=never --cpuset-cpus=5,6 --cpus=2 --memory=256m --memory-swap=256m \
  -v "$PWD:/lab:ro" -w /lab/source "$py" python -B /lab/compare.py > results.jsonl
sha256sum results.jsonl

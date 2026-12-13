set -eu
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
    -v "$PWD:/lab:ro" -v "$PWD/atomic-transfer.py:/lab/scripts/harbor_transfer_drill.py:ro" -w /lab \
    python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d sh -ec '
    . /lab/install.sh >&2
    python -B scripts/harbor_transfer_drill.py "$EMDA_SERVER" --tenants 8 --overload --stalled-replies'

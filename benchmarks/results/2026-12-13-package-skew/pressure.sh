set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
    -v "$PWD:/lab:ro" -w /lab "$py" python -B scripts/harbor_transfer_drill.py \
    /lab/candidate/bin/emda-server --tenants 8 --overload --stalled-replies >pressure.json
sha256sum pressure.json

set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
sha256sum target/release/emda-server scripts/harbor_transfer_drill.py
for name in standard pressure; do
  set --
  if [ "$name" = pressure ]; then set -- --overload --stalled-replies; fi
  docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
    -e MALLOC_ARENA_MAX=2 -v "$PWD/target/release/emda-server:/server:ro" \
    -v "$PWD/scripts:/repo/scripts:ro" -v "$PWD/deploy/harbor:/repo/deploy/harbor:ro" \
    -v "$PWD/sdk/python:/repo/sdk/python:ro" -w /repo "$py" \
    python -B scripts/harbor_transfer_drill.py /server --tenants 8 "$@" > "$name.json" 2> "$name.err" || {
      tail -28 "$name.err"; exit 1;
    }
  sha256sum "$name.json"
done

set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
sed 's/if worker == "beta":/if False:/' scripts/harbor_transfer_drill.py > scripts/stale.py
grep -q 'if False:' scripts/stale.py
if docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
   -e MALLOC_ARENA_MAX=2 -v "$PWD/target/release/emda-server:/server:ro" \
   -v "$PWD/scripts:/repo/scripts:ro" -v "$PWD/deploy/harbor:/repo/deploy/harbor:ro" \
   -v "$PWD/sdk/python:/repo/sdk/python:ro" -w /repo "$py" \
   python -B scripts/stale.py /server --tenants 2 > stale.json 2> stale.err; then exit 1; fi
test ! -s stale.json
grep -F 'forbidden(lambda: session.kv_get_many(handoff))' stale.err
grep -Fx 'RuntimeError: restricted operation unexpectedly succeeded' stale.err

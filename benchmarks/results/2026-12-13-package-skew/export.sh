set -eu
for tag in v0.8.0 v0.9.0; do
  for obj in "$tag^{commit}" "$tag^{tree}" "$tag:sdk" "$tag:sdk/python" "$tag:sdk/node" "$tag:sdk/python/emda_db.py" "$tag:sdk/node/index.js"; do
    git rev-parse --verify "$obj"
  done
done | sort -u | git pack-objects --stdout > sdk.pack

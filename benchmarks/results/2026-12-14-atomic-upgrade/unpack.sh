set -eu
sha256sum -c pins
for label in 0.8.0 0.9.0 candidate; do
    mkdir "$label"
    tar xzf "$label.tar.gz" --strip-components=1 -C "$label"
    (cd "$label"; sha256sum -c SHA256SUMS)
done
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --network none --pull=never -v "$PWD:/lab" -w /lab "$rust" sh -ec '
  cp /usr/bin/git git
  git init -q --bare refsdb
  export GIT_DIR=/lab/refsdb
  git index-pack --stdin < sdk.pack
  for v in 0.8.0 0.9.0; do
    sha=$(python3 -c "import json,sys;print(json.load(sys.stdin)[\"commit\"])" < "$v/BUILD-INFO.json")
    git update-ref "refs/tags/v$v" "$sha"
    git rev-parse "v$v^{commit}"
    for f in sdk/node/index.js sdk/python/emda_db.py; do
      git show "v$v:$f" > released-sdk
      sha256sum released-sdk
    done
  done'

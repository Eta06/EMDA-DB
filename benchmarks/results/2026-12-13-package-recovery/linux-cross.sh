set -eu
image=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
run() {
  docker run --rm --pull=never --network=none --cpus=1 --memory=512m --memory-swap=512m \
    -v "$PWD/package:/pkg:ro" -v "$PWD/scripts:/scripts:ro" -v "$PWD/sdk:/sdk:ro" -v "$PWD/cross:/cross" \
    -w /cross "$image" python -B /scripts/cross_host_restore.py "$1" \
      /pkg/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server "/cross/$2-archives" "/cross/$2-key"
}
run verify mac >cross/linux-verify.json
run create linux >cross/linux-create.json

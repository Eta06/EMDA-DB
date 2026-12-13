set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:/lab" -w /lab -e CARGO_INCREMENTAL=0 "$rust" sh -ec '
    for arm in A B; do
      cp "$arm.rs" src/bin/emda_server/project.rs
      cargo build --locked --release --features server,packed-sql --bin emda-server -j2
      cp target/release/emda-server "$arm"
      sha256sum "$arm.rs" "$arm" >&2
    done'
mkdir -m700 scratch
docker run --rm --pull=never --cpus=2 --memory=128m --memory-swap=128m --network=none \
  -v "$PWD:/lab" -w /lab -e TMPDIR=/lab/scratch -e PYTHONPATH=sdk/python "$py" \
  python3 -B probe.py A B ABBABAAB

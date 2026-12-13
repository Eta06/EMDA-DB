set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
before=package/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server
echo "eab33cb23eccf270fc9197024a68bfd341330d2bcaab9103e6d2971cbf74ef99  $before" | sha256sum -c -
docker run --rm --network none --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:$PWD" -w "$PWD/point" -e CARGO_TARGET_DIR="$PWD/target" -e CARGO_INCREMENTAL=0 -e CARGO_HOME="$PWD/cargo" "$rust" \
  cargo build --release --locked --offline --features server,packed-sql --bin emda-server -j2
sha256sum "$before" target/release/emda-server
for i in 1 2 3; do
  docker run --rm --network none --pull=never --cpus=2 --memory=256m --memory-swap=256m \
    -v "$PWD:/lab:ro" -w /lab/point "$py" python -B -m scripts.benchmarks.kv_wire_ab \
    "/lab/$before" /lab/target/release/emda-server >"linux-point-$i.json"
  sha256sum "linux-point-$i.json"
done

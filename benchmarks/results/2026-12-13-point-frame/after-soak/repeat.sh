set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
before=package/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server
echo "eab33cb23eccf270fc9197024a68bfd341330d2bcaab9103e6d2971cbf74ef99  $before" | sha256sum -c -
echo "8f11224eed14d7e6099d596bc528563dd95f7c6666abbf335b2467e5fd4d88b2  target/release/emda-server" | sha256sum -c -
mkdir quiet
date -u
for i in 1 2 3 4 5 6; do
  docker run --rm --network none --pull=never --cpus=2 --memory=256m --memory-swap=256m \
    -v "$PWD:/lab:ro" -w /lab/point "$py" python -B -m scripts.benchmarks.kv_wire_ab \
    "/lab/$before" /lab/target/release/emda-server >"quiet/linux-point-$i.json"
  sha256sum "quiet/linux-point-$i.json"
done
date -u

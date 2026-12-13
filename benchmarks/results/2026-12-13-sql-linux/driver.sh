set -eu
export TMPDIR="$PWD/scratch"
mkdir -m700 scratch
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
for arm in baseline candidate; do
  touch "$arm/src/lib.rs" "$arm/src/bin/emda_server/main.rs"
  docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
    -v "$PWD:/work" -w "/work/$arm" -e CARGO_TARGET_DIR=/work/target -e CARGO_INCREMENTAL=0 "$rust" \
    cargo build --locked --release --features server,packed-sql --bin emda-server -j2
  cp target/release/emda-server "$arm-server"
  sha256sum "$arm-server"
done
if cmp -s baseline-server candidate-server; then exit 2; fi
cd candidate
python3 -B -m unittest scripts.tests.test_economy_sql_linux
date -u
python3 -B -m scripts.benchmarks.economy_sql_linux ../baseline-server ../candidate-server --cycles 4 > ../linux.json
date -u
cd ..
sha256sum linux.json
test -z "$(ls -A scratch)"

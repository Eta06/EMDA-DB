set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
docker run --rm --pull=never --cpus=2 --memory=2200m --memory-swap=2200m \
  -v "$PWD:/lab" -w /lab -e CARGO_INCREMENTAL=0 "$rust" sh -ec '
    for arm in A B; do
      cp "$arm/live_key.rs" src/log/
      cp "$arm/compact.rs" "$arm/compact_stream.rs" src/store/
      cargo build --locked --release --example economy_index_bench -j2
      cp target/release/examples/economy_index_bench "trial/$arm"
    done
    sha256sum trial/A trial/B' >&2
docker run --rm --pull=never --cpus=2 --memory=64m --memory-swap=64m --network=none \
  -v "$PWD/trial:/trial" -w /trial "$rust" sh -ec '
    sh run.sh
    cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events >&2'

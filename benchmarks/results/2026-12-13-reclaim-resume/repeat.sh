set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
mkdir repeat
cp trial/A trial/B run.sh repeat/
docker run --rm --pull=never --cpus=2 --memory=64m --memory-swap=64m --network=none \
  -v "$PWD/repeat:/trial" -w /trial "$rust" sh -ec '
    sha256sum A B >&2
    sh run.sh
    cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events >&2'

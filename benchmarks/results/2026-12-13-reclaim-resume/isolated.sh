set -eu
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
mkdir independent
cp trial/A trial/B independent/
cd independent
# Populate a fresh copy inside each cgroup, never drop the host page cache.
for prefix in 25000 250000 0; do
  mkdir "$prefix"
  cp -a "../trial/$prefix/saved" "$prefix/saved"
  cp "../trial/$prefix/managed.checkpoint" "$prefix/base"
  for arm in B A A B A B B A A B B A B A A B; do
    echo "prefix=$prefix arm=$arm"
    docker run --rm --pull=never --cpus=2 --memory=64m --memory-swap=64m --network=none \
      -v "$PWD:/trial" -w /trial "$rust" sh -ec '
        cp -a --reflink=never "$1/saved" "$1/store"
        cp --reflink=never "$1/base" "$1/managed.checkpoint"
        "./$2" economy "$1" 250000 reclaim
        ./A economy "$1" 250000 scan
        cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events >&2
        rm -rf "$1/store" "$1/managed.checkpoint"' sh "$prefix" "$arm"
  done
done

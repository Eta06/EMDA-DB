set -eu
docker run --rm --pull=never --cpuset-cpus=2 --memory=512m --memory-swap=512m -v "$PWD:/work" -w /work -e CARGO_HOME=/work/cache rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 cargo run --release

set -eu
docker run --rm --pull=never --network none --cap-drop ALL --security-opt no-new-privileges --cpus=3 --memory=3200m --memory-swap=3200m \
 --tmpfs /emda-fill:rw,nosuid,nodev,noexec,size=80m,nr_inodes=256 \
 -v "$PWD:/work" -w /work -e CARGO_HOME=/work/.cargo-cache -e CARGO_INCREMENTAL=0 \
 -e CARGO_PROFILE_TEST_DEBUG=0 -e EMDA_ENOSPC_CONFIRM=disposable-tmpfs-only \
 rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 \
 cargo test --locked --offline --features server,packed-sql -j3 --lib checkpoint_store::delta_quota::tests::overlap_ -- --include-ignored --nocapture --test-threads=1

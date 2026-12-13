set -eu
image=debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
for probe in enospc_tmpfs checkpoint_delta_enospc; do
  binary=$(find "$PWD/target/debug" -type f -name "$probe-*" -executable)
  test -x "$binary"
  sha256sum "$binary"
  docker run --rm --pull=never --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /data:rw,size=8m,nr_inodes=64,nosuid,nodev,noexec \
    --mount "type=bind,src=$binary,dst=/probe,readonly" \
    -e EMDA_ENOSPC_ROOT=/data -e EMDA_ENOSPC_DIR=/data -e EMDA_ENOSPC_CONFIRM=disposable-tmpfs-only \
    "$image" /probe --ignored --nocapture
done

set -eu
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
for v in 0.8.0 0.9.0; do
  docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m \
    -v "$PWD:/lab:ro" -w /lab -e GIT_DIR=/lab/refsdb -e EMDA_SERVER=/lab/candidate/bin/emda-server \
    -e EMDA_RELEASED_SERVER=/lab/$v/bin/emda-server -e OLD="$v" -e MODE="$1" "$py" sh -ec '
    . /lab/install.sh
    export PATH="/lab:$PATH"
    python -V; node -v; openssl version
    sha256sum "$EMDA_RELEASED_SERVER" "$EMDA_SERVER"
    if test "$MODE" = recovery; then
      python -B scripts/check_packaged_recovery.py
      python -B scripts/crash_upgrade_drill.py "$EMDA_RELEASED_SERVER" "$EMDA_SERVER"
      mkdir -m 700 /tmp/restore
      python -B scripts/cross_host_restore.py create "$EMDA_RELEASED_SERVER" /tmp/restore/archives /tmp/restore/key
      python -B scripts/cross_host_restore.py verify "$EMDA_SERVER" /tmp/restore/archives /tmp/restore/key
    elif test "$MODE" = matrix; then
      python -B scripts/sdk_upgrade_matrix.py "$EMDA_RELEASED_SERVER" "$EMDA_SERVER" \
        --released-version "$OLD" --rust-client target/release/examples/kv_upgrade_client
    else
      exit 1
    fi' >"$1-$v.log" 2>&1 || { tail -15 "$1-$v.log"; exit 1; }
  sha256sum "$1-$v.log"
done

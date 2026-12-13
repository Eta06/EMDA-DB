set -eu
export PATH=/lab/tools:$PATH PYTHONDONTWRITEBYTECODE=1
umask 077
cd /lab
sha256sum -c checks
python -V; node -v; openssl version
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
cd candidate
python scripts/package_linux_release.py verify --tag v0.9.0 --commit 009477df6a758b627d3560bc4e5709114ece79b8 --source-date-epoch 1797158571 --directory linux-release
name=emda-db-0.9.0-x86_64-unknown-linux-gnu
tar xzf linux-release/$name.tar.gz -C "$scratch"
(cd "$scratch/$name" && sha256sum -c SHA256SUMS)
export EMDA_SERVER="$scratch/$name/bin/emda-server"
cmp target/release/emda-server "$EMDA_SERVER"
sha256sum "$EMDA_SERVER" target/release/examples/kv_upgrade_client target/release/examples/tls_identity_client
"$EMDA_SERVER" --version
for v in 0.8.0 0.9.0; do
  path="$scratch/$v"
  mkdir "$path"
  tar xzf "/lab/$v.tar.gz" -C "$path"
  old="$path/emda-db-$v-x86_64-unknown-linux-gnu"
  (cd "$old" && sha256sum -c SHA256SUMS)
  export EMDA_RELEASED_SERVER="$old/bin/emda-server"
  "$EMDA_RELEASED_SERVER" --version
  commit=$(python -c 'import json,sys;print(json.load(open(sys.argv[1]))["commit"])' "$old/BUILD-INFO.json")
  echo "Baseline $v $commit"
  test "$commit" = "$(git rev-parse --verify "refs/tags/v$v^{commit}")"
  python scripts/check_packaged_recovery.py
  python scripts/sdk_upgrade_matrix.py "$EMDA_RELEASED_SERVER" "$EMDA_SERVER" --released-version "$v" --rust-client target/release/examples/kv_upgrade_client
  python scripts/cross_host_restore.py create "$EMDA_RELEASED_SERVER" "$path/archives" "$path/key"
  python scripts/cross_host_restore.py verify "$EMDA_SERVER" "$path/archives" "$path/key"
done
python scripts/cross_host_restore.py create "$EMDA_SERVER" "$scratch/archives" "$scratch/key"
python scripts/cross_host_restore.py verify "$EMDA_SERVER" "$scratch/archives" "$scratch/key"
echo PASS-recovery

set -eu
out=$1
mkdir "$out"
git show afc1b244:src/remote/wire_hex.rs > "$out/base.rs"
cp src/remote/wire_hex.rs "$out/wire_hex.rs"
sed -n '/^pub(super) fn decode_put(/,/^}/p' src/bin/emda_server/protocol.rs |
  sed 's/^pub(super) fn/fn/' > "$out/put.rs"
cp "$(dirname "$0")/probe.rs" "$out/"

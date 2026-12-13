set -eu
export TMPDIR="$PWD/scratch"
cd candidate
for mode in default pinned; do
  test ! -e "../reverse-$mode.json"
  flags=
  if test "$mode" = pinned; then flags=--pinned; fi
  date -u
  python3 -B -m scripts.benchmarks.sql_scope_linux ../candidate-server ../baseline-server --cycles 4 $flags > "../reverse-$mode.json"
  (cd .. && sha256sum "reverse-$mode.json")
done
date -u
test -z "$(ls -A "$TMPDIR")"

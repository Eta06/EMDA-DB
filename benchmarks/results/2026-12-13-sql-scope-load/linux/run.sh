set -eu
export TMPDIR="$PWD/scratch"
cd candidate
python3 -B -m unittest scripts.tests.test_sql_scope_linux scripts.tests.test_economy_sql_linux
for mode in pinned default; do
  test ! -e "../$mode.json"
  flags=
  if test "$mode" = pinned; then flags=--pinned; fi
  date -u
  python3 -B -m scripts.benchmarks.sql_scope_linux ../baseline-server ../candidate-server --cycles 4 $flags > "../$mode.json"
  (cd .. && sha256sum "$mode.json")
done
date -u
test -z "$(ls -A "$TMPDIR")"

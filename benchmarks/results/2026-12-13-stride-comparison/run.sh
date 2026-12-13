#!/bin/bash
# Rebuild in an isolated tree. Use a scratch parent on a local disk.
set -euo pipefail
arm=${1:-word2}
case "$arm" in
    word2) change=word.patch ;;
    exact) change=exact.patch ;;
    *) echo 'usage: bash run.sh [word2|exact]' >&2; exit 2 ;;
esac
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/../../.."
q=$(mktemp -d "${TMPDIR:-/tmp}/emda-stride-probe.XXXXXXXX")
trap 'rm -rf "$q"' EXIT
mkdir "$q/srcbase"
git archive 3039d76c Cargo.toml Cargo.lock src tests/fixtures examples scripts/tests/fixtures |
    tar xf - -C "$q/srcbase"
cp "$here"/{pair.py,build.sh} "$q/"
cat "$here/probe.rs" >> "$q/srcbase/src/checkpoint_store/tests/inline_values.rs"
cd "$q"
cp srcbase/src/checkpoint_view.rs orig.rs
(cd srcbase && patch -s -p1 < "$here/$change")
sh build.sh "$arm"
cp orig.rs srcbase/src/checkpoint_view.rs
sh build.sh base2
python3 pair.py base2 "$arm"
cat "base2-$arm.jsonl"

#!/bin/bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/../../.."
q=$(mktemp -d "${TMPDIR:-/tmp}/emda-kv17.XXXXXXXX")
trap 'rm -rf "$q"' EXIT
mkdir "$q/srcbase"
git archive 26dd933c Cargo.toml Cargo.lock src tests/fixtures examples scripts/tests/fixtures |
    tar xf - -C "$q/srcbase"
cp "$here/../2026-12-13-stride-comparison/build.sh" "$q/"
cat "$here/probe.rs" >> "$q/srcbase/src/checkpoint_store/tests/inline_values.rs"
cd "$q"
sh build.sh base2
(cd srcbase && patch -s -p1 < "$here/kv17.patch")
sh build.sh kv17
shasum -a 256 base2 kv17 >&2
python3 "$here/pair.py" base2 kv17
python3 "$here/analyze.py" base2-kv17.jsonl kv17 >&2
cat base2-kv17.jsonl

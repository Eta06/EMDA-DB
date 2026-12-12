#!/bin/bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/../../.."
scratch=$(mktemp -d "${1:?supply a temporary parent directory}/inline.XXXXXXXX")
trap 'rm -rf "$scratch"' EXIT
export TMPDIR="$scratch" CARGO_INCREMENTAL=0
for rev in v0.8.0 9905718f; do
    mkdir "$scratch/$rev"
    git archive "$rev" Cargo.toml Cargo.lock src tests/fixtures examples | tar -x -C "$scratch/$rev"
    cat "$here/probe.rs" >> "$scratch/$rev/src/checkpoint_store/tests/inline_values.rs"
    (
        cd "$scratch/$rev"
        export CARGO_TARGET_DIR="$PWD/target"
        cargo test --release --lib --locked --offline --no-run -j 4 --message-format=json > build.jsonl
        python3 - <<'PY' > binary
import json
for line in open('build.jsonl'):
    obj = json.loads(line)
    if obj.get('executable') and obj['target']['kind'] == ['lib']:
        print(obj['executable'])
PY
        test -x "$(cat binary)"
    )
    du -sh "$scratch" >&2
done
echo 'pair,revision,inline,session,reads,elapsed_ns'
for pair in 1 2 3 4 5 6; do
    revs=(v0.8.0 9905718f)
    if ((pair % 2 == 0)); then revs=(9905718f v0.8.0); fi
    for rev in "${revs[@]}"; do
        (
            cd "$scratch/$rev"
            "$(cat binary)" compare_inline_session_reads --nocapture > run.log || { cat run.log >&2; exit 1; }
            test "$(grep -c '^PROBE,' run.log)" -eq 4
            sed -n "s/^PROBE,/$pair,$rev,/p" run.log
        )
    done
done

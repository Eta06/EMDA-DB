#!/bin/bash
# Run with bash from the repository root. Keep instrumentation off the working tree.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/emda-cache.XXXXXXXX")
echo "Disposable probe directory: $work"
export CARGO_TARGET_DIR="$work/target" CARGO_INCREMENTAL=0
mkdir "$work/probe"
git archive 3ef52c48 Cargo.toml Cargo.lock src examples tests/fixtures scripts sdk/python |
    tar xf - -C "$work/probe"
touch "$work/probe/.disposable-sql-probe"
for arm in 78fb219a 4bf5022c 3ef52c48 adaptive; do
    ref=$arm
    if [[ $arm = adaptive ]]; then ref=3ef52c48; fi
    git show "$ref:src/bin/emda_server/project.rs" > "$work/probe/src/bin/emda_server/project.rs"
    git show 3ef52c48:scripts/benchmarks/sql_scope_load.py > "$work/probe/scripts/benchmarks/sql_scope_load.py"
    (
        cd "$work/probe"
        if [[ $arm = adaptive ]]; then git apply "$here/adaptive.patch"; fi
        python3.15 -B "$here/instrument.py"
        cargo build --locked --release --features server,packed-sql --bin emda-server
        cp "$CARGO_TARGET_DIR/release/emda-server" "$work/$arm"
    )
done
cd "$work/probe"
measure_lookups() {
    python3.15 -B -m scripts.benchmarks.sql_scope_load "../$1" "../$2" --requests 3072 --cycles 4 > "../$3.json"
}
measure_lookups 78fb219a 3ef52c48 fifo
measure_lookups 4bf5022c 3ef52c48 deferred
measure_lookups 3ef52c48 adaptive adaptive
cp "$here/tallies.py" "$work/"
python3.15 -B "$work/tallies.py"

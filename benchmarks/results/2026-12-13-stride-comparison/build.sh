set -eu
cd "$(dirname "$0")"
q=$PWD
cd srcbase
export CARGO_TARGET_DIR="$q/target" CARGO_INCREMENTAL=0
cargo test --release --lib --locked --offline --no-run -j4 --message-format=json > "$q/$1.jsonl" 2>"$q/$1.log"
exe=$(python3 -c 'import sys,json; print(next(x["executable"] for x in map(json.loads,sys.stdin) if x.get("executable") and x["target"]["kind"]==["lib"]))' < "$q/$1.jsonl")
cp "$exe" "$q/$1"
"$q/$1" compare_inline_session_reads --nocapture >"$q/$1.smoke" 2>&1

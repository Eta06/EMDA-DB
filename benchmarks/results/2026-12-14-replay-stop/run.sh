#!/bin/sh
set -eu
d=$(dirname "$0")
work=$1
ref=$2
mkdir "$work/$ref"
git archive "$ref" Cargo.toml Cargo.lock src examples tests/fixtures scripts/tests/fixtures | tar xf - -C "$work/$ref"
cat "$d/probe.rs" >>"$work/$ref/src/checkpoint_store/delta_store/tests.rs"
cd "$work/$ref"
touch src/checkpoint_store/delta_store/tests.rs
CARGO_TARGET_DIR="$work/target" cargo test --locked --offline --release --lib measure_stop_after_capture -- --nocapture

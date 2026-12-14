#!/bin/sh
set -eu
d=$(dirname "$0")
work=$1
ref=$2
name=$3
git archive "$ref" Cargo.toml Cargo.lock src examples | tar -xf - -C "$work"
cat "$d/probe.rs" >> "$work/src/remote.rs"
cd "$work"
echo 'fn main() { database_engine::remote::run_frame_probe(); }' > src/bin/frame_probe.rs
CARGO_TARGET_DIR="$PWD/target" cargo build --offline --release --locked --features remote-client --bin frame_probe
cp target/release/frame_probe "$name"

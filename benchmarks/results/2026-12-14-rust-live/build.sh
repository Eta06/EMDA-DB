#!/bin/sh
set -eu
d=$(dirname "$0")
t=$1
for rev in 555dec1e 697c0693; do
    mkdir "$t/$rev"
    git archive "$rev" Cargo.toml Cargo.lock src examples | tar xf - -C "$t/$rev"
    cp "$d/client.rs" "$t/$rev/src/bin/live.rs"
    touch "$t/$rev/src/remote.rs"
    (cd "$t/$rev"; CARGO_TARGET_DIR="$t/target" cargo build --locked --offline --release --features remote-client --bin live)
    cp "$t/target/release/live" "$t/$rev-client"
done

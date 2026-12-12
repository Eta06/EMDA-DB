#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../../.."
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
file=src/bin/emda_server/protocol.rs
{
 git show "v0.9.0-alpha.1:$file" | sed -n '/^pub fn hex(/,/^}/p' | sed 's/pub fn hex(/pub fn old(/'
 sed -n '/^pub fn hex(/,/^}/p' "$file"
 cat benchmarks/results/2026-12-12-hex/probe.rs
} > "$temp/probe.rs"
rustc --edition 2024 -O "$temp/probe.rs" -o "$temp/probe"
"$temp/probe"

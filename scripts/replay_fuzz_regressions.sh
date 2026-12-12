#!/usr/bin/env bash
# Replay known inputs without installing nightly or running a mutation campaign.
set -euo pipefail
cd "$(dirname "$0")/../fuzz"
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0
targets=(bounded_rebuild checkpoint_worker managed_checkpoint document_membership_union document_range_planner sql)
bins=()
for target in "${targets[@]}"; do bins+=(--bin "$target"); done
cargo +stable build --locked "${bins[@]}"
output=$(cargo +stable metadata --locked --no-deps --format-version 1 |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["target_directory"])')
for target in "${targets[@]}"; do
    seeds=("${target//_/-}-seeds/"*)
    test -f "${seeds[0]}"
    "$output/debug/$target" "${seeds[@]}"
done

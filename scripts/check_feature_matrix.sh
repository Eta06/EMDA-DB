#!/usr/bin/env bash
# Check every distinct public library and server feature set without dev dependencies.
set -euo pipefail
cd "$(dirname "$0")/.."
toolchain=${1:-1.85.0}
for features in '' packed-sql remote-client encrypted-backup \
    packed-sql,remote-client packed-sql,encrypted-backup \
    remote-client,encrypted-backup packed-sql,remote-client,encrypted-backup \
    server server,packed-sql
do
    printf 'Rust %s, features %s\n' "$toolchain" "${features:-none}"
    cargo "+$toolchain" check --locked --lib --bins --no-default-features --features "$features"
done

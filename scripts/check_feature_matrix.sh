#!/usr/bin/env bash
# Check every distinct public library, server and downstream consumer feature set.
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
    # SQLite dev dependencies require a newer toolchain than the library baseline.
    cargo +stable check --locked --test public_consumer --no-default-features --features "$features"
done

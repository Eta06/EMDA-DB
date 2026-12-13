set -eu
rustc -V
cargo build --locked --release --features server,packed-sql --bin emda-server --lib -j2
cargo build --locked --release --features server,packed-sql --example kv_upgrade_client --example tls_identity_client -j2
cargo metadata --locked --format-version 1 --features server,packed-sql --filter-platform x86_64-unknown-linux-gnu > metadata.json
python3 scripts/package_linux_release.py build --tag v0.9.0 --commit 009477df6a758b627d3560bc4e5709114ece79b8 --source-date-epoch 1797158571 --binary target/release/emda-server --cargo-metadata metadata.json --output linux-release
sha256sum linux-release/*

set -eu
sed 's/\[u8; 64\]/[u8; 65536]/g;s/\[b.\x78.; 64\]/[b\x27x\x27; 65536]/g' examples/durable_kv_write_bench.rs > examples/large.rs
grep 'let mut value' examples/large.rs
docker run --rm --pull=never -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo rust:1-bookworm cargo build --release --locked --example durable_kv_write_bench --example large
cp target/release/examples/durable_kv_write_bench "$1-small"
cp target/release/examples/large "$1-large"
sha256sum "$1-small" "$1-large"

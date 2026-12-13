set -eu
mkdir work
python3 -B instrument.py
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 cargo build --locked --release --features server,packed-sql -j2 --bin emda-server
cp target/release/emda-server server
sha256sum server gather_mixed.py src/store/commit.rs
for spec in 'steady 4 4000 3' 'burst 4 4000 1' 'depart 4 4000 1' 'steady 1 1000 1'; do
    set -- $spec
    date -u
    python3 -B gather_mixed.py --binary server --sdk sdk/python --work work --profiles ordinary --pattern "$1" --clients "$2" --ops "$3" --cycles "$4" > "$1-$2.jsonl"
done
sha256sum *.jsonl > SHA256SUMS

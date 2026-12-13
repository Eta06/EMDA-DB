set -eu
r=benchmarks/results/2026-12-13
rust=rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94
py=python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
cp "$r-rust-batch-decode/batch_decode.rs" examples/
cp src/bin/emda_server/project.rs after.rs
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m -v "$PWD:/work" -w /work -e CARGO_INCREMENTAL=0 "$rust" sh -ec '
rustc --version
for arm in before after; do
  cp "$arm.rs" src/bin/emda_server/project.rs
  cargo build --locked --release --features server,packed-sql --bin emda-server --example batch_decode -j2
  cp target/release/emda-server "$arm"
done
cp target/release/examples/batch_decode client
sha256sum before.rs after.rs before after client'
cmp after.rs src/bin/emda_server/project.rs
if cmp -s before after; then exit 1; fi
mkdir out
docker run --rm --pull=never --network none --cpus=2 --memory=512m --memory-swap=512m -v "$PWD:/work:ro" -v "$PWD/out:/out" -w /work -e EMDA_SERVER=/work/after "$py" sh -ec '
python -V
openssl version
(cd sdk/python && python -B -m unittest test_kv_get_many_tls test_conditional_kv)
for i in 1 2 3 4 5 6; do
  python -B benchmarks/results/2026-12-13-batch-frame/run.py /work/before /work/after /work/client > "/out/$i.txt"
  python -B benchmarks/results/2026-12-13-batch-frame/analyze.py "/out/$i.txt" > "/out/$i.summary"
done'
sha256sum out/*.txt

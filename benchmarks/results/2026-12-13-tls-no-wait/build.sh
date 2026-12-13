set -eu
mkdir -p work
docker run --network none --rm --pull=never -v "$PWD:/lab" -w /lab rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 sh -ec 'gzip -dc gather.patch.gz | git apply -'
python3 - <<'PY'
from pathlib import Path
p=Path("src/store/commit.rs")
s=p.read_text()
call="""                if state.gather.enabled() {
                    state = self.gather(state)?;
                }
"""
assert s.count(call)==1 and "if !state.gather.enabled()" in s
p.write_text(s.replace(call, ""))
PY
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m -v "$PWD:/lab" -w /lab -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 cargo build --locked --release --features server,packed-sql -j2 --bin emda-server
cp target/release/emda-server server
sha256sum server gather.patch.gz gather_mixed.py src/store/commit.rs

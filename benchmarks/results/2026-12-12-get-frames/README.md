# GET response processing over persistent TLS

On a Mac arm64 with Python 3.15.2, OpenSSL 4.1.0 and Rust 1.100.0,
we compared server and Python SDK revisions independently. A is
`4afb7f16` for both. B changes only the server to `5a3f94ac`. C changes
only the SDK. D changes both. Each series ran eight rounds in the order
ABDC, BCAD, CDBA, DACB, then repeated those four orders. Each arm started
a fresh server on the same stores. Each profile and size used a new
session with 64 warmups and repeated reads of one key.

The [driver](cross.py) uses the [previous workload](../2026-12-12-payload/trial.py).
All 622,592 timed reads per series matched the expected bytes. Rates
include the comparison. Latency ends before the comparison. Absolute
rates and p99 are medians across rounds. Relative changes are medians
of within-round changes. CPU covers the Python process only.

| Profile | Bytes | A ops/s | B vs A | C vs A | D vs A | D ops/s | p99 µs A → D | Driver CPU D vs A |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 64 | 45342 | +0.5% | +3.3% | +2.5% | 46555 | 38.1 → 37.3 | -6.7% |
| ordinary | 1024 | 40903 | +0.8% | +4.7% | +6.2% | 43308 | 40.5 → 38.2 | -7.2% |
| ordinary | 16384 | 13013 | +9.9% | +11.8% | +24.0% | 16160 | 109.4 → 86.8 | -17.0% |
| ordinary | 65536 | 4511 | +14.3% | +16.1% | +35.1% | 6095 | 288.8 → 218.7 | -21.1% |
| economy | 64 | 45504 | +0.0% | +2.9% | +2.5% | 46760 | 37.3 → 35.4 | -6.6% |
| economy | 1024 | 40985 | +1.1% | +4.3% | +5.9% | 43400 | 41.4 → 37.8 | -6.8% |
| economy | 16384 | 13052 | +9.9% | +11.4% | +23.9% | 16168 | 106.7 → 88.6 | -17.0% |
| economy | 65536 | 4520 | +14.2% | +15.9% | +34.9% | 6092 | 277.6 → 219.9 | -21.0% |

Both components helped at 64 KiB. Changing both improved throughput
by about 35% and reduced driver CPU per operation by 21% in each profile.
The [first series](overlap/raw.jsonl) overlapped a local SDK test suite
in its second half. It showed similar 64 KiB changes (+35% and +36%)
but higher small-value p99 in some ordinary runs. The table uses the
full repeat after that suite exited. This workload measures warm loopback
reads of four keys per store. It gives no estimate for random storage
misses, large indexes, writes or performance against another database.

## Reproduce

```sh
set -eu
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for revision in 4afb7f16 5a3f94ac; do
  mkdir "$tmp/$revision"
  git archive "$revision" Cargo.toml Cargo.lock src sdk/python examples | tar xf - -C "$tmp/$revision"
  (
    cd "$tmp/$revision"
    export CARGO_TARGET_DIR="$PWD/target" CARGO_INCREMENTAL=0
    cargo build --locked --release --features server,packed-sql --bin emda-server -j 4
    cp target/release/emda-server server
  )
done
probe=benchmarks/results/2026-12-12-get-frames
PYTHONPATH=scripts:benchmarks/results/2026-12-12-payload python3.15 -B "$probe/cross.py" "$tmp/4afb7f16" "$tmp/5a3f94ac" >"$tmp/raw.jsonl"
cp "$probe/report.py" "$tmp/"
python3.15 "$tmp/report.py"
```

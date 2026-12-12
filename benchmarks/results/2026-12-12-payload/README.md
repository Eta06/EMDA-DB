# Warm single-key TLS reads by payload size

We built matched macOS arm64 server and Python SDK pairs from
`v0.9.0-alpha.1` and `9f20be2a` using Rust 1.100 and Python 3.15.2.
The [raw samples](raw.jsonl) include server hashes. Eight paired rounds
alternate old/new and new/old. The first old server writes four keys per
profile before timing. Each subsequent server opens those same files.
Each size uses a fresh persistent TLS session with 64 warmup reads
followed by repeated reads of one key. Every timed value was checked
byte-for-byte. There were 311,296 timed reads across the two profiles.

| Profile | Bytes | Old ops/s | New ops/s | Paired change | Old p99 µs | New p99 µs | Driver CPU/GET change |
|---|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 64 | 44509 | 45697 | +2.6% | 36.7 | 35.8 | -4.1% |
| ordinary | 1024 | 38510 | 41351 | +7.4% | 39.6 | 38.7 | -6.3% |
| ordinary | 16384 | 11508 | 13085 | +13.7% | 114.0 | 102.2 | -4.2% |
| ordinary | 65536 | 3962 | 4548 | +14.7% | 298.2 | 266.1 | +0.2% |
| economy | 64 | 44646 | 45870 | +2.7% | 34.8 | 33.4 | -4.2% |
| economy | 1024 | 38433 | 41553 | +8.0% | 39.2 | 37.5 | -6.7% |
| economy | 16384 | 11484 | 13096 | +14.0% | 116.1 | 101.4 | -4.4% |
| economy | 65536 | 3973 | 4529 | +14.2% | 308.1 | 273.6 | +0.3% |

Rates and p99 are medians across runs. Percentage changes are medians
of within-pair changes. The throughput window includes verification.
The single-call latency ends before the comparison. CPU is measured in
the Python driver only. The server and SDK changed together. The test
does not estimate separate contributions, disk misses, a large checkpoint
working set, writes, or performance relative to other databases.

## Reproduce

Use independent build targets. The setup detected identical server
digests when sharing a Cargo target between Git archives. We cleaned
the application build before recompiling the second worker. A separate
initial startup failed because the two test projects reused a credential.
The recorded comparison uses distinct credentials and distinct binaries.

```sh
set -eu
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for revision in v0.9.0-alpha.1 9f20be2a; do
  mkdir "$tmp/$revision"
  git archive "$revision" Cargo.toml Cargo.lock src sdk/python examples | tar xf - -C "$tmp/$revision"
  (
    cd "$tmp/$revision"
    export CARGO_TARGET_DIR="$PWD/target" CARGO_INCREMENTAL=0
    cargo build --locked --release --features server,packed-sql --bin emda-server -j 4
    cp target/release/emda-server server
  )
done
probe=benchmarks/results/2026-12-12-payload
PYTHONPATH=scripts python3.15 -B "$probe/trial.py" "$tmp/v0.9.0-alpha.1" "$tmp/9f20be2a" >"$tmp/raw.jsonl"
cp "$probe/report.py" "$tmp/"
python3.15 "$tmp/report.py"
```

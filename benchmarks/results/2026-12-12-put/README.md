# Persistent single-writer KV PUT on macOS arm64

Compare `9f20be2a` with `4afb7f16`. This measures the combined effect of
server hex decoding and Python framing on loopback TLS. Storage, witness
updates, commit acknowledgements and syncs are unchanged.

Each of eight pairs runs both revisions on fresh stores in alternating
order. For each profile and size open a new persistent session, write
16 warmup keys and then 512, 512, 256 or 160 distinct keys respectively.
Each value is the SHAKE-256 output for its size and ordinal. Restart
the server after both profiles, then re-read every key and check its exact
bytes. A build emits rows only after verification succeeds. The full
series covers 46,080 timed writes and 2,048 warmups.

| Profile | Bytes | Old ops/s | New ops/s | Paired change | Old p99 µs | New p99 µs | Driver CPU/PUT change |
|---|---:|---:|---:|---:|---:|---:|---:|
| ordinary | 64 | 273 | 278 | +2.9% | 4191.6 | 4347.9 | +6.9% |
| ordinary | 1024 | 272 | 300 | +3.1% | 4528.7 | 4328.7 | -3.1% |
| ordinary | 16384 | 257 | 323 | +9.2% | 4696.0 | 4242.2 | -30.0% |
| ordinary | 65536 | 239 | 252 | +3.9% | 5331.6 | 5691.9 | -36.7% |
| economy | 64 | 280 | 279 | -1.8% | 4489.3 | 4895.5 | -0.6% |
| economy | 1024 | 269 | 289 | +12.1% | 4335.2 | 4343.1 | -2.3% |
| economy | 16384 | 271 | 293 | -5.4% | 4679.3 | 4426.9 | -28.1% |
| economy | 65536 | 237 | 261 | +9.5% | 5547.9 | 5209.0 | -36.1% |

For 64 KiB, driver CPU fell in all eight pairs in each profile and
throughput increased in six of eight pairs in each profile. Results for
small payloads and latency tails were mixed. For 64-byte economy writes
p99 rose in five pairs, and for ordinary 64 KiB writes it rose in five.
The 16 KiB economy paired throughput change is negative even though
the medians of the two columns increase. No general speedup follows.

Rates and p99 are medians across runs. Changes are medians within pairs.
CPU covers only the driver. With few observations p99 is sensitive to
individual stalls. See [raw timings](raw.jsonl) for maxima. This test
covers one Mac and small working sets with synchronous writes. It cannot
establish Linux performance, concurrent throughput or competitor rankings.

The initial setup hit a 256-key test quota. Recorded runs use 4,096
keys per store, a 64 MiB ordinary log and a 128 MiB economy budget.
An exploratory series predating the SDK fix to preserve the full
Unicode encoding error object is excluded. All recorded requests use
valid keys and the committed SDKs.

## Reproduce

Run on Rust 1.100.0, Python 3.15.2 and OpenSSL 4.1.0.

```sh
set -eu
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for revision in 9f20be2a 4afb7f16; do
  mkdir "$tmp/$revision"
  git archive "$revision" Cargo.toml Cargo.lock src sdk/python examples | tar xf - -C "$tmp/$revision"
  (
    cd "$tmp/$revision"
    export CARGO_TARGET_DIR="$PWD/target" CARGO_INCREMENTAL=0
    cargo build --locked --release --features server,packed-sql --bin emda-server -j 4
    cp target/release/emda-server server
  )
done
probe=benchmarks/results/2026-12-12-put
PYTHONPATH=scripts:benchmarks/results/2026-12-12-payload python3.15 -B "$probe/writes.py" "$tmp/9f20be2a" "$tmp/4afb7f16" >"$tmp/raw.jsonl"
cp "$probe/report.py" "$tmp/"
python3.15 "$tmp/report.py"
```

## Follow-up on 64-byte economy latency

The first series showed higher p99 on the economy profile at 64 bytes.
Repeat only that case with 12 alternating pairs and 1,024 measured writes
per run, reusing the same built executables. All 24,576 timed values and
384 warmups matched after restart. The p99 medians were 4.201 and 4.207 ms.
Within pairs, p99 fell in seven of twelve and changed by a median of
−0.71%. Elapsed time changed by −0.35%. This run did not reproduce
a consistent regression or show a meaningful small-write speedup.

For the [follow-up data](small.jsonl), use the command above with
`CASES = [(64, 1024)]`, `for profile in ("economy",):` and
`for pair in range(12):` in a copy of writes.py. Save stdout to
small.jsonl alongside raw.jsonl. [small_report.py](small_report.py)
checks order and binary identities, then prints each metric, old and new
medians in nanoseconds, median paired percentage change and number of
pairs where the new value was smaller.

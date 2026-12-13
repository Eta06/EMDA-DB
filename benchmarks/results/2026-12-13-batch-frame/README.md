# Direct batch reply framing

Both arms use the same Rust client from 6c990e54, which already contains
the faster client decoder. Only the server changes. The candidate encodes
hex directly in a pre-sized response, avoiding intermediate JSON strings
and the subsequent serializer pass. This does not remove storage reads,
the original binary value buffers, TLS buffers or client decoding.

Median of eight process means per arm in microseconds per call (clean.txt).

| Keys × bytes | Ordinary A → B | Change | Economy A → B | Change |
|---|---:|---:|---:|---:|
| 1 × 64 | 24.98 → 25.44 | +1.8% | 25.70 → 25.85 | +0.6% |
| 64 × 64 | 33.63 → 28.99 | −13.8% | 33.14 → 28.59 | −13.7% |
| 64 × 1984 | 224.25 → 160.72 | −28.3% | 223.92 → 160.84 | −28.2% |
| 4 × 32512 | 210.38 → 148.33 | −29.5% | 210.43 → 148.19 | −29.6% |

The single small batch remains sensitive to noise. Its ordinary p99 rose
from 60.25 to 66.65 µs while its median fell from 16.29 to 15.88 µs.
The overlapping pass had the opposite mean direction for ordinary.
The median process p99 fell for every multi-key shape in both profiles.
These changes are relative to the same client and cannot be added to
the [earlier client gains](../2026-12-13-rust-batch-decode/README.md).

## Method

macOS arm64, rustc 1.100.0, loopback TLS. Each of 16 fresh server processes
serves one ordinary and one economy run. Each profile uses its own client
process with one persistent session. The server order is ABBA BAAB BAAB ABBA.
Each run checks every value, including 32 warmups per shape, outside the
timed client method. Each file covers 121,600 timed calls. Rows give trial,
profile, server, bytes per value, key count, calls, mean, p50 and p99 in ns.

The first pass (overlap.txt) partially overlapped local compilation and tests.
Use clean.txt for the comparison. These repeated reads cover hot data on one
machine. They do not establish WAN performance, memory savings in RSS,
concurrency scaling, or the behavior of mixed cold reads.

## Replay

In a disposable 6c990e54 checkout copy the [Rust probe](../2026-12-13-rust-batch-decode/batch_decode.rs)
into examples/ and build both the server and probe. Save the two executables
as a and client under an absolute scratch directory TMP. In the candidate
tree build the server with the same features and save it as b.

    cargo build --offline --locked --release --features server,packed-sql --bin emda-server --example batch_decode
    cargo build --offline --locked --release --features server,packed-sql --bin emda-server

Run from the candidate repository root using Python 3.15 with hybrid TLS.

    p=benchmarks/results/2026-12-13-batch-frame
    python3.15 -B "$p/run.py" "$TMP/a" "$TMP/b" "$TMP/client" > "$TMP/replay.txt"
    python3.15 -B "$p/analyze.py" "$TMP/replay.txt"

Recorded executable SHA-256 digests

    e492a93d58a60498af9b948e93bda19477e5299cf7353e81068c956bf960b63b  a
    1ba9c6b8df8afc1a235a63f91679dad4d547ef92750d9212a385bc7a0cb33fb6  b
    14ab5dc22628d8d320098bc8cb9d2ccd196d81017f4a820288d7bd63e29ae337  client

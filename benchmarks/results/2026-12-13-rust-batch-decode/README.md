# Rust kv_get_many over loopback TLS

Median of eight process means per client and profile, in microseconds per call.
The server stays at a478e3ae. The candidate shares the server's checked
lowercase hex decoder with the Rust client. This measures the full session
method, including transport and server work, on macOS arm64, rustc 1.100.0.

| Keys × bytes | Ordinary old → new | Change | Economy old → new | Change |
|---|---:|---:|---:|---:|
| 1 × 64 | 16.21 → 19.60 | +20.9% | 15.25 → 19.35 | +26.9% |
| 64 × 64 | 48.77 → 33.58 | −31.2% | 48.62 → 33.52 | −31.1% |
| 64 × 1984 | 551.38 → 225.43 | −59.1% | 550.76 → 225.05 | −59.1% |
| 4 × 32512 | 539.77 → 210.94 | −60.9% | 539.02 → 211.10 | −60.8% |

The small single-key batch regressed when measured first. A separate order
control (four process means per arm and profile) moved it last and found
−16.8% ordinary and −14.2% economy. The cause remains unresolved. The
multi-key reductions persisted in that control. These local, sequential,
repeated-key measurements cannot establish WAN, concurrent or disk-bound
gains. They do not measure the single-key kv_get method.

Each process opens a session and excludes 32 warmups per shape. Every
response is compared byte for byte outside the timed method. The three
runs cover 182,400 timed calls. Rows give profile, client argument label,
bytes per value, keys, timed calls, mean ns, p50 ns and p99 ns.

## Reproduce

Copy batch_decode.rs to examples/ in separate baseline (a478e3ae) and
candidate trees. In each run the following and save the example as a or b
respectively. Save the baseline server as server in the same scratch directory.

    cargo build --locked --release --features server,packed-sql --bin emda-server --example batch_decode

From the candidate root with TMP pointing at that scratch directory, use
Python 3.15 with hybrid TLS support. Redirect output to fresh files.

    p=benchmarks/results/2026-12-13-rust-batch-decode
    export EMDA_SERVER="$TMP/server"
    python3.15 -B "$p/run.py" "$TMP/a" "$TMP/b" > "$TMP/trials.txt"
    python3.15 -B "$p/run.py" "$TMP/b" "$TMP/a" > "$TMP/reverse.txt"

Move the (64, 1, 2000) tuple last in each example and rebuild both clients
as lasta and lastb. Keep the original server.

    python3.15 -B "$p/run.py" "$TMP/lasta" "$TMP/lastb" > "$TMP/last.txt"
    cp "$p/analyze.py" "$TMP/"
    (cd "$TMP" && python3.15 -B analyze.py)

The analyzer swaps the labels for reverse.txt and reports last.txt separately.

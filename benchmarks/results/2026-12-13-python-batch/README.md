# Python Session.kv_get_many over loopback TLS

The Python SDK decodes compact batch replies of at least 32 KiB from
the frame buffer. It checks each field against lowercase hex or null.
Other spellings use the existing JSON path. Both paths enforce the
127 KiB aggregate limit. Generic requests still return JSON values.

macOS arm64, Python 3.15.2, one client, same [release-mode development
server B](../2026-12-13-kv-key-buffer/README.md) throughout. A is the
SDK from a0824934, B is the updated SDK. Each file starts with the three
executable or source SHA-256 hashes. Timings are nanoseconds in the files.
Below are medians of eight session means and eight nearest-rank session
p99s per arm, in microseconds. Lower is better.

| Profile | Keys × bytes | Mean A → B | Change | p99 A → B |
|---|---:|---:|---:|---:|
| Ordinary | 64 × 64 | 47.19 → 47.89 | +1.5% | 73.38 → 79.08 |
| Economy | 64 × 64 | 46.79 → 47.38 | +1.3% | 61.62 → 79.67 |
| Ordinary | 64 × 1984 | 335.87 → 273.99 | −18.4% | 424.83 → 360.08 |
| Economy | 64 × 1984 | 335.92 → 273.87 | −18.5% | 423.40 → 346.88 |
| Ordinary | 4 × 32512 | 325.24 → 257.00 | −21.0% | 413.10 → 330.50 |
| Economy | 4 × 32512 | 325.87 → 256.79 | −21.2% | 408.02 → 323.83 |

[Main run](final.jsonl) used 32 warmups and 300 timed calls per session,
in ABBABAABBAABABBA order. Each batch requests a single hot key repeatedly
to isolate response cost. All 28,800 timed calls and warmups matched the
expected bytes. Each call includes SDK encoding, transport, server work
and decoding. Validation against the expected list runs outside the timer.

Small replies use ordinary JSON parsing. Their p99 rose in both profiles,
so a [second control](control.jsonl) reversed arm assignments and used
2,000 timed calls per session. All 64,000 calls passed. Ordinary mean
changed by +0.3% and p99 by +7.2% (64.17 → 68.79 µs). Economy mean changed
by −0.5% and p99 by −2.4% (66.08 → 64.52 µs). The ordinary tail remains
a watch item. This comparison cannot establish production latency,
distinct-key throughput, cold reads or gains on Linux.

A [repeat](repeat.jsonl) with the combined driver showed mean reductions
of 18.0–21.2% for the two large shapes. Its [longer small control](repeat-control.jsonl)
showed ordinary p99 falling 2.6% and economy p99 falling 2.0%. The small
ordinary p99 increase did not reproduce consistently. All four runs
together checked 185,600 timed calls plus 8,192 warmups.

## Reproduce

From the repository root, set EMDA_SERVER to the absolute path of the
release-mode development server. Use a new temporary directory for the
old SDK. The driver combines the two runs with a control flag.

```sh
scratch=$(mktemp -d)
git show a0824934:sdk/python/emda_db.py > "$scratch/base.py"
export PYTHONPATH="$PWD/sdk/python:$scratch"
driver=benchmarks/results/2026-12-13-python-batch/run.py
python3.15 -B "$driver" > "$scratch/main.jsonl"
python3.15 -B "$driver" --control > "$scratch/control.jsonl"
```

[Linux repeats and small-batch controls](linux/README.md) cover the same SDK pair on x86-64.

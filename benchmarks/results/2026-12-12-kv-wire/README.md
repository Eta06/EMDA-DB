# Warm KV GET over loopback TLS

The Python decoder accounted for most of the improvement on larger values.
Changing the server alone had little effect on median latency. Each cell
gives the median of four per-run percentiles in microseconds, before → after.

| Change | Profile | Value | p50 | p99 |
|---|---|---:|---:|---:|
| Server | Ordinary | 64 B | 25.0 → 25.1 | 59.4 → 64.7 |
| Server | Ordinary | 4 KiB | 86.5 → 85.9 | 138.5 → 132.4 |
| Server | Ordinary | 64 KiB | 1383.4 → 1371.6 | 1868.0 → 1739.2 |
| Server | Economy | 64 B | 24.9 → 25.1 | 57.7 → 60.5 |
| Server | Economy | 4 KiB | 86.0 → 85.8 | 131.3 → 133.2 |
| Server | Economy | 64 KiB | 1367.7 → 1364.7 | 1693.6 → 1659.1 |
| Python | Ordinary | 64 B | 24.4 → 21.4 | 58.0 → 35.2 |
| Python | Ordinary | 4 KiB | 85.6 → 38.6 | 120.1 → 53.1 |
| Python | Ordinary | 64 KiB | 1343.2 → 247.5 | 1615.9 → 320.9 |
| Python | Economy | 64 B | 24.4 → 21.4 | 55.0 → 38.5 |
| Python | Economy | 4 KiB | 85.6 → 38.5 | 121.6 → 64.1 |
| Python | Economy | 64 KiB | 1343.1 → 247.9 | 1617.5 → 327.7 |

On macOS arm64 with Python 3.15.2 and OpenSSL 4.1.0, each fresh server
hosted both profiles. One persistent TLS session per profile read eight
preloaded binary values per size after warmup. Each run checked all
2,048 small, 1,024 medium and 192 large responses per profile byte for byte.
Four alternating pairs reversed profile order halfway through. Each file
covers 52,224 timed reads. No memory cap, competing writers or disk misses
were required. This measures a warm single client, with only 192 samples
for the largest per-run p99. It cannot establish fleet performance.

[Server runs](server.json) compare bd579f17 and 525e6902 using the bd579f17
Python SDK in both arms (the before SDK hash in [Python runs](python.json)).
The first harness predates SDK hash recording. Python runs hold the server
at 525e6902 and compare bd579f17 and 0b9467e2 clients.

## Reproduction

Build each server revision in a separate source and target directory using
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
Set BEFORE and AFTER to the respective absolute executable paths. For the
server run, copy the [driver](../../../scripts/benchmarks/kv_wire_ab.py)
into the bd579f17 tree at the same path and run the first command there.
Run the remaining commands from 0b9467e2.

```sh
python3.15 -m scripts.benchmarks.kv_wire_ab "$BEFORE" "$AFTER"
tmp=$(mktemp -d)
git show bd579f17:sdk/python/emda_db.py > "$tmp/old.py"
python3.15 -m scripts.benchmarks.kv_wire_ab "$AFTER" "$AFTER" --before-sdk "$tmp/old.py"
python3.15 - "$tmp/old.py" sdk/python/emda_db.py <<'PY'
import runpy, sys, tracemalloc
raw = bytes(range(256)) * 511
payload = raw.hex()
class Stub:
    def request(self,*args,**kwargs): return payload
for path in sys.argv[1:]:
    get = runpy.run_path(path)['_OperationMethods'].kv_get
    assert get(Stub(),'key') == raw
    tracemalloc.start()
    assert get(Stub(),'key') == raw
    print(path, tracemalloc.get_traced_memory()[1])
    tracemalloc.stop()
PY
```

The isolated 130,816-byte decoding check peaked at 16,421,332 and 392,826
traced bytes respectively. It excludes the prebuilt hex string, TLS, JSON
parsing and process overhead. These are Python allocations, not RSS.

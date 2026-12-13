# Python atomic write encoding

With 16 values of 4 KiB each, preparing a request used about 83% less
client CPU in both profiles. Economy throughput improved in 8 of 8
pairs. Ordinary improved in 5 of 8, a small and less consistent effect.
These results apply to the Python client. Server code, the wire format
and the number of durable acknowledgements stayed fixed.

| Profile | Value bytes | Encoding µs A → B | Driver CPU ms A → B | Keys/s A → B | Request p50 µs A → B |
|---|---:|---:|---:|---:|---:|
| Ordinary | 4096 | 449.7 → 77.6 | 187.7 → 131.2 | 5437 → 5543 | 2833 → 2720 |
| Economy | 4096 | 485.0 → 78.2 | 180.4 → 142.4 | 5344 → 6095 | 2945 → 2587 |
| Ordinary | 64 | 40.1 → 41.1 | 59.6 → 55.9 | 9210 → 10302 | 1661 → 1478 |
| Economy | 64 | 42.5 → 40.5 | 49.4 → 55.2 | 10623 → 10632 | 1412 → 1457 |

At 64 bytes the results vary by profile and metric. The median of
ordinary request maxima rose 18%. No consistent small-value gain is
established. An [earlier pilot](pilot.json) converted every batch twice
and showed a 9.5% ordinary small-value throughput decline. We kept
single-pass construction for all-small batches. On the first value of
at least 512 bytes the final implementation converts earlier small
entries back to bytes once. Late transitions have correctness tests
but no separate speed measurement.

The [Linux](linux.jsonl) and [macOS](mac.jsonl) Python allocation probes
agreed. For 16 immutable 4 KiB values, ASCII-key peaks fell from
399,747 to 276,105 bytes. Using an emoji in each key changed those peaks
to 1,189,845 and 276,137 bytes. Mutable inputs require a snapshot
(342,169 bytes for ASCII keys on B). With 64-byte immutable values and
ASCII keys, both peaks were 12,611 bytes.

## Method and limits

Linux x86-64, Python 3.15.3, one client using a persistent TLS connection.
Both arms used the same release server built at `41fa66b3`, with a
shared two-CPU and 512 MiB container limit. The baseline SDK is from
that revision. B is the revised encoder. See [results.json](results.json)
for SHA-256 identities, environment and every trial.

Each arm starts a new disposable server, writes one warmup key, times 128
requests of 16 fresh keys each, then restarts the server and verifies
all 2,048 values. Eight matched pairs per size and profile alternate
which profile runs first and balance A-first and B-first order. All
4 KiB trials precede the 64-byte trials. The 64 trials check 131,072
values. This is clean restart verification on a shared host. Connection
setup, restart and verification fall outside keys/s. Driver CPU includes
setup and readback, excluding child CPU and the separate encoding loop.

Before each trial, 500 in-memory preparations of the same 16-key frame
measure Python process CPU from entry validation through frame assembly.
The script checks the final frame hash against the paired arm. The
[summary script](review.py) checks pair order, counts and frame agreement.
The table uses medians of trial metrics. The small number of observations
and storage variability limit conclusions about request latency.

## Reproduce

Export `41fa66b3` into a fresh directory, add these shell scripts and
Python probes at its root and copy the updated SDK and its test there
as candidate.py and test_kv_put_many.py. Keep the original sdk/python
directory in place. With the pinned Docker images cached, run

```sh
sh build.sh
sh ab.sh >results.json
python3 review.py
sh live.sh
python3.15 -B memory.py sdk/python/emda_db.py candidate.py
```

The separate memory probe uses tracemalloc after warmup with input
objects already built. It checks byte equality and reports the peak
during one frame preparation, including the resulting frame. It excludes
network buffers, process RSS and server memory.

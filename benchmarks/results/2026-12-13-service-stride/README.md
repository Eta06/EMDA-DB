# Uniform checkpoint blocks with service-shaped keys

The service prefixes user keys with a namespace byte. A 16-byte user
key therefore missed the earlier [16-byte comparison](../2026-12-13-stride-comparison).
On two 17-byte distributions, comparing the first byte and then the
remaining 16 as a big-endian integer reduced median time in all eight
cases. The first byte participates even for dissimilar namespaces.
Other lengths retain the existing ordering.

Median nanoseconds per verified read, baseline → candidate. The count
in parentheses is the number of adjacent pairs won out of eight.

| 16 ASCII hex digits after K | Inline snapshot | Inline transaction | Log snapshot | Log transaction |
|---|---:|---:|---:|---:|
| Counter | 144.5 → 129.5 (8) | 133.8 → 124.5 (8) | 396.3 → 388.2 (6) | 394.9 → 382.4 (8) |
| Scattered | 146.6 → 137.7 (5) | 149.2 → 138.2 (8) | 411.5 → 390.0 (8) | 410.5 → 388.5 (8) |

The 4-, 16- and 40-byte controls ranged from 3.07% faster to 3.05%
slower. The largest slowdown was a skewed 16-byte inline transaction
(128.2 → 132.1 ns, only one pair won). Recheck this trade-off on Linux.
These are warm embedded point sessions on one macOS arm64 host. The
probe excludes network, authentication, opening and transaction commit.
It cannot predict whole-request gains or cold storage behavior.

## Reproduction

Run from this directory with the Cargo dependencies available offline.
The script applies the [measured patch](kv17.patch) to an archive of
26dd933c. The integrated change adds tests and explains the checked
slice conversions with expect. No change to storage bytes or checksums.

```sh
bash run.sh > fresh.jsonl
python3 analyze.py fresh.jsonl
python3 analyze.py base2-kv17.jsonl
```

Four ABBA cycles, 2,048 keys per fixture, 64-byte values and 262,144
timed reads per cell per process. All 100,663,296 timed reads checked
the returned bytes and each run checked admission counts. Timings in
[the raw file](base2-kv17.jsonl) are total nanoseconds per cell.

Release test executable SHA-256 digests

- base2 `eee0a8f24844e009d4f3defc8cc36418cf5d30eff95b0ccd02bc2c9969a29046`
- kv17 `2d43502bb7485fb8eafc6a8e1bde8d6cd7d5ad786d4829ee9c1133ec9acd8c80`

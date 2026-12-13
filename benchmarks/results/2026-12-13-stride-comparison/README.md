# Short prefix comparison in uniform checkpoint blocks

The baseline is 3039d76c. The [first candidate](word.patch) compares
the first eight bytes as big-endian integers when both keys have at least
eight bytes. A tie compares the remaining slices. Short keys use the
original slice comparison. The [second candidate](exact.patch)
uses a single big-endian 128-bit comparison only for two 16-byte keys,
with ordinary slice comparison otherwise. Only the binary search inside a block whose
encoded entries have uniform size changes.

## Results and decision

Use the exact-length comparison. It reduced the median time for both
16-byte distributions in all four session and storage combinations.
For inline transactions both distributions improved in every adjacent
pair. The prefix candidate had a larger gain on scattered inline keys
but a 4.48% slowdown on shared-prefix inline snapshots.

Median nanoseconds per read over eight processes for each build in the
**exact** comparison. Each pair shows baseline → candidate.

| Keys | Inline snapshot | Inline transaction | Log snapshot | Log transaction |
| --- | ---: | ---: | ---: | ---: |
| Scatter (16 B) | 152.0 → 143.7 | 153.8 → 147.0 | 404.8 → 400.4 | 408.3 → 399.9 |
| Skew (16 B) | 153.8 → 138.0 | 143.3 → 135.3 | 407.8 → 392.0 | 399.3 → 387.4 |
| Short (4 B) | 140.6 → 142.1 | 139.4 → 139.4 | 382.0 → 382.4 | 384.2 → 384.3 |
| Shared (40 B) | 155.6 → 156.4 | 151.2 → 151.2 | 410.3 → 419.8 | 417.3 → 419.9 |

The 16-byte size is the **encoded** key length. A service KV key also
has a namespace byte. The fallback cases cost up to 2.30% more in
these medians. This is a trade-off on one machine. The inline scatter
snapshot won five of eight pairs, and the log scatter snapshot also
won five. No improvement is established for other key lengths, other
CPUs or production traffic. Both experiments keep the same storage
format, checksums and admission checks. The integrated change adds an
explanatory comment and tests to the measured engine change.

## Workload

The [probe](probe.rs) times snapshot and read-set transaction point sessions
on macOS arm64 with Rust 1.100.0. Each cell uses 2,048 distinct keys with
64-byte values containing the key number. Each session warms up with 8,192
reads and times 262,144 reads in a deterministic permuted sequence. Every
read checks the returned value and admission length. Setup, open, fold
and transaction commit fall outside the timer. This workload fits in
cache and measures elapsed time, including allocation and assertions.
It does not measure physical reads, CPU cycles or TLS throughput.

- Scatter uses a permuted high word followed by the key number.
- Shared uses 32 identical bytes followed by the key number.
- Short uses four-byte big-endian integers.
- Skew uses a zero high word for at least 15 of every 16 entries.

Each store also contains the original fixture key. A block containing that
key can fall back to variable-width landmarks. The first smoke attempts
at 4,096 keys exceeded the transaction read-set limit. Both builds used
2,048 keys for all recorded trials. Each comparison used four ABBA cycles with
fresh test processes, 67,108,864 timed reads per comparison.

## Reproduction

Run with the dependencies available offline. The script uses a temporary
archive and removes it after measurement. The [prefix trials](base2-word2.jsonl) and [exact trials](base2-exact.jsonl)
use nanoseconds per cell, true for inline and false for log-backed values.

```sh
bash run.sh word2 > prefix.jsonl
python3 analyze.py prefix.jsonl word2
bash run.sh exact > exact.jsonl
python3 analyze.py exact.jsonl exact
```

Measured test binary SHA-256 digests

- base2 `43207dd38b369e13c58e460f1a0919390168cbb1bd93234ce7436454879857ee`
- word2 `b51c814997edbdb2ffe3d8b78dc93de27c8e5c2268080d541d54d5fa5e8c3c1d`
- exact `8e166e30754a7023446468ff1e4b40e671ba37d2a9e2c522ec2385110884015f`

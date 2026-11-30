# Compare packed short index keys as words

The candidate adds a numeric comparison of the inline key's
zero-padded bytes followed by its length. Equal padded bytes
order the shorter key first. Keys longer than 15 bytes keep
the slice comparator. Tests compare borrowed ordering and
equality across lengths 0–17, zero suffixes and heap keys.
The key and value encodings on disk are outside this diagnostic.

The standalone Rust harness measures insertion into a BTreeMap
using the two inline-key comparators. Each run inserts 524,288
distinct entries and checks every sorted key and value after
timing. It compares ordered eight-byte keys, permuted eight-byte
keys, and permuted keys with 25% of entries using a sixteen-byte
key. Each host verified 22,020,096 exact pairs in 42 runs.
The Aydin run pinned two CPUs. The macOS scheduler selected
the CPUs for the local ARM64 run.

The comparator won all seven paired rounds with eight-byte keys
on both hosts. Mixed key lengths improved in seven of seven
on macOS and four of seven on Aydin. The timings cover index
insertion without storage or commit coordination. Full engine
comparison is in progress.

| Host | Keys | Slice median (ms) | Word median (ms) | Paired wins |
| --- | --- | ---: | ---: | ---: |
| macOS ARM64 | ordered | 47.92 | 24.95 | 7/7 |
| macOS ARM64 | random | 51.64 | 41.05 | 7/7 |
| macOS ARM64 | mixed | 59.67 | 51.59 | 7/7 |
| Aydin x86-64 | ordered | 147.59 | 69.14 | 7/7 |
| Aydin x86-64 | random | 163.13 | 109.48 | 7/7 |
| Aydin x86-64 | mixed | 228.71 | 158.86 | 4/7 |

[Source, toolchains, paired timings and test log](raw-results.tar.gz).

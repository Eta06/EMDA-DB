# Ordered KV index key shape and memory diagnostic

This macOS ARM64 memory-only fixture compares the original vector
key, boxed slices, and two possible inline encodings in Rust's
ordered map. The 24-byte inline build stores keys up to 15 bytes
inside the index entry. The packed build fits up to eight bytes
with a nonzero last byte in a 16-byte entry. Longer keys and keys
ending in a real zero use boxed storage, preserving arbitrary
bytes and ordering. Both packed-key unit tests passed with the
current compiler and Rust 1.85.0.

Each process inserts and looks up 262,144 keys in separate
permutations. It then compares every ordered entry and value
against the fixture. All 120 cases checked 31,457,280 exact
ordered pairs. Five rotated rounds ran per key shape. The zero
shape uses distinct eight-byte keys ending in zero. The mixed
shape contains equal counts of 8-, 15-, 16- and 32-byte keys.
CPU and peak RSS cover the full process.

Packed storage reduced peak RSS for eight-byte and mixed shapes.
On the all-zero-ending and long-key shapes, it used the same
median RSS as boxed keys. It increased the 32-byte lookup time
from 35.19 to 43.24 ms and increased 15-byte lookup time versus
both the boxed and 24-byte inline builds. The durable Store
benchmark is a separate qualification step.

| Key shape | Build | Header (bytes) | Insert (ms) | Lookup (ms) | Inserts/s | Lookups/s | CPU (s) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 8 | vec | 24 | 29.08 | 35.16 | 9,015,691 | 7,456,302 | 0.066 | 19.81 |
| 8 | boxed | 16 | 25.65 | 32.50 | 10,219,159 | 8,065,825 | 0.064 | 17.20 |
| 8 | inline | 24 | 25.80 | 28.56 | 10,159,439 | 9,179,984 | 0.058 | 15.73 |
| 8 | packed | 16 | 26.31 | 29.55 | 9,961,992 | 8,870,638 | 0.058 | 13.19 |
| zero | vec | 24 | 28.24 | 36.69 | 9,283,747 | 7,145,590 | 0.073 | 19.81 |
| zero | boxed | 16 | 26.36 | 35.57 | 9,945,252 | 7,370,030 | 0.067 | 17.20 |
| zero | inline | 24 | 26.07 | 28.43 | 10,054,554 | 9,219,183 | 0.059 | 15.73 |
| zero | packed | 16 | 28.38 | 35.70 | 9,238,311 | 7,342,087 | 0.068 | 17.20 |
| 15 | vec | 24 | 28.23 | 32.56 | 9,286,008 | 8,050,838 | 0.068 | 19.81 |
| 15 | boxed | 16 | 26.96 | 30.07 | 9,722,977 | 8,718,082 | 0.062 | 17.20 |
| 15 | inline | 24 | 26.61 | 26.53 | 9,850,285 | 9,882,608 | 0.057 | 15.75 |
| 15 | packed | 16 | 29.57 | 34.79 | 8,864,764 | 7,534,759 | 0.068 | 17.20 |
| 16 | vec | 24 | 32.60 | 35.60 | 8,041,309 | 7,363,725 | 0.074 | 19.81 |
| 16 | boxed | 16 | 30.83 | 36.14 | 8,502,887 | 7,252,892 | 0.070 | 17.20 |
| 16 | inline | 24 | 34.37 | 40.40 | 7,626,664 | 6,488,311 | 0.080 | 19.81 |
| 16 | packed | 16 | 31.70 | 35.51 | 8,269,907 | 7,381,436 | 0.074 | 17.20 |
| 32 | vec | 24 | 32.44 | 43.86 | 8,079,663 | 5,976,353 | 0.086 | 23.83 |
| 32 | boxed | 16 | 32.24 | 35.19 | 8,131,564 | 7,449,318 | 0.073 | 21.23 |
| 32 | inline | 24 | 33.95 | 46.78 | 7,722,544 | 5,603,288 | 0.090 | 23.81 |
| 32 | packed | 16 | 33.44 | 43.24 | 7,839,147 | 6,062,792 | 0.083 | 21.23 |
| mixed | vec | 24 | 32.49 | 40.30 | 8,069,663 | 6,505,217 | 0.081 | 20.83 |
| mixed | boxed | 16 | 31.44 | 39.23 | 8,338,289 | 6,682,474 | 0.076 | 18.23 |
| mixed | inline | 24 | 32.89 | 36.44 | 7,970,618 | 7,193,014 | 0.077 | 18.81 |
| mixed | packed | 16 | 32.56 | 37.19 | 8,050,127 | 7,049,227 | 0.078 | 17.23 |

The [summary](summary.json) and [raw archive](raw-results.tar.gz)
include case counts, source, compiler versions and every sample.

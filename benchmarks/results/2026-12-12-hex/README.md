# Server hexadecimal encoding

Run `bash run.sh` here in a checkout containing the tagged baseline and
the optimized source. The probe compiles both functions with Rust 1.100
and `-O`. After one warmup pair it alternates order across eight pairs
at each size. It checks equal output, includes allocation and deallocation,
and records total nanoseconds for each implementation. Divide each time
by repetitions before taking the median.

| Input | [macOS arm64](mac.csv) old → new ns | [Linux x86_64](linux.csv) old → new ns |
| --- | ---: | ---: |
| 64 B | 64 → 25 | 271 → 94 |
| 1 KiB | 790 → 129 | 3,952 → 485 |
| 16 KiB | 11,957 → 1,565 | 61,992 → 6,597 |

The Linux run used the same extracted source on Atlas with one CPU in
`rust:1-bookworm`. This measures only conversion of binary bytes to
lowercase hex. It excludes JSON framing, TLS, client processing, disk
reads and sync. It cannot explain millisecond-scale commit latency.

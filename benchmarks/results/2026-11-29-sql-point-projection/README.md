# Borrowed SQL point projection

The release baseline was `35f8907aa46ab01d5d27cad54a97ec0d59d2d98a`.
The [engine patch](engine.patch.gz) contains the candidate. Both binaries
used the same benchmark source and Rust 1.100.0 on Apple M6, macOS 27.0
and APFS. The candidate projects ordinary scalar rows from validated
borrowed fields, using the owned decoder for escaped or complex JSON.

Each run seeded 4,096 rows, half with unescaped strings and half with
escaped strings. Each store and row shape had 2,048 warm-up reads and
8,192 measured prepared reads. Both executables ran nine times in
interleaved order. Each read verified all four result fields. Seeding
and correctness assertions were outside the timed region. No writes
ran during the reads. This is an embedded, single-client measurement.

| Store and row shape | Baseline median | Candidate median | Baseline p95 | Candidate p95 |
| --- | ---: | ---: | ---: | ---: |
| Ordinary, unescaped | 2.500 µs | 2.084 µs | 3.084 µs | 3.625 µs |
| Ordinary, escaped | 1.958 µs | 1.917 µs | 2.167 µs | 2.541 µs |
| Checkpoint, unescaped | 2.000 µs | 1.792 µs | 2.084 µs | 1.958 µs |
| Checkpoint, escaped | 2.042 µs | 2.000 µs | 2.166 µs | 2.166 µs |

The medians fell 17% and 10% on the ordinary and checkpoint unescaped
paths. Ordinary-store pooled p95 rose for both shapes. Ordinary-store
unescaped run medians ranged from 2.334–2.917 µs for baseline and
1.625–3.541 µs for candidate. The checkpoint unescaped result was more
consistent. The findings support a median gain for this fixture, with
ordinary-store tail latency still requiring investigation.

Use `cargo run --locked --release --example sql_pk_read_bench`. The
[baseline](baseline.jsonl.gz) and [candidate](final.jsonl.gz) files
preserve 73,728 latencies for each store and shape. SHA-256 values were
`621af3598a0673fdd96e8336e1bcee73806ec2e674575fefb35743533d50abd9`
and `dbdb8b142dd6f7433f23ab48033dd6669d75bcba4f52dbe91923a1d3f9e7a49b`.

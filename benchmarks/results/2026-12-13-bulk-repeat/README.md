# Repeated locations in bounded KV reads

macOS arm64, rustc 1.100.0, default features, release profile. Times are
median nanoseconds per **64-slot call** over six fresh processes per arm.
Each process writes 64 adjacent keys with 1,984-byte values, checkpoints
them, reopens the ordinary store and then the checkpoint view, and
reads a cyclic sequence of the first N keys. Each case checks all values
before and after timing, warms up 128 calls, and times 10,000 calls
including allocation and drop. Each call returns 124 KiB of value data.

| Store | Distinct keys | Baseline | Final | Time change |
| --- | ---: | ---: | ---: | ---: |
| Ordinary | 64 | 15341 | 15066.5 | −1.8% |
| Ordinary | 16 | 9402.5 | 5714.5 | −39.2% |
| Ordinary | 1 | 7417.5 | 2949.5 | −60.2% |
| Checkpoint | 64 | 13229 | 12967 | −2.0% |
| Checkpoint | 16 | 10344 | 6540 | −36.8% |
| Checkpoint | 1 | 8705 | 4138 | −52.5% |

[Final measurements](final.txt) use a = 96e42263 and c = this change.
The reader computes one CRC per distinct byte range in each coalesced
buffer and compares it against every expected checksum. The checkpoint
reader fills its existing inline result slots. Small span metadata
reserves up to 64 slots on the first small value. This trades some spare
space on sparse hits for fewer reallocations on dense reads. The
[earlier pass](trials.txt) used b = the same change without the reserve.
In that pass ordinary all-distinct time rose 1.8%. Treat the small
all-distinct differences as inconclusive. The baseline already coalesces
these log reads. No reduction in disk I/O was measured.

To repeat, copy [the probe](bulk_repeat.rs) to examples/bulk_repeat.rs
in each source tree and run `cargo build --locked --release --example bulk_repeat`.
Save target/release/examples/bulk_repeat as a and c respectively. Run
`c a a c a c c a c a a c` in sequence. Prefix each output line with the
arm name to obtain the raw table. Columns are arm, store, distinct key
count and integer ns/call.

This is a warm, local, log-backed workload with contiguous values.
It excludes TLS, server encoding, inline values, active writers and
memory pressure. It cannot predict end-to-end speedups or tail latency.

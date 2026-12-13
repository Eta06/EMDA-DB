# Point probes inside verified checkpoint blocks

Compare bb55a8c2 with the point lookup change in this commit. After a
landmark seek, smaller keys need only a bounds check and the encoded
length to advance to the next entry. The checkpoint is validated at
open, the block digest checked on fill, and the matching entry still
undergoes location and inline CRC validation. Skipped values no longer
receive an incidental second CRC check during a point lookup. Ordered
iteration still decodes each visited entry.

## Warm reads on macOS 27 arm64, Rust 1.100.0

Four ABBA cycles. The table gives independent medians of eight processes
per build and the change relative to the baseline median. All four cycles
showed faster inline reads in both session types.

| Point session | Baseline ns/read | Candidate ns/read | Change |
|---|---:|---:|---:|
| Inline snapshot | 130.884 | 114.145 | −12.79% |
| Inline read-set transaction | 112.008 | 105.167 | −6.11% |
| Log snapshot | 377.632 | 381.140 | +0.93% |
| Log read-set transaction | 356.370 | 356.059 | −0.09% |

Each session performs 262,144 timed reads over 512 keys with 64-byte
values, after warmup. Each checks every value and the admission count.
The separate log-backed 500,000-key control used the release example.
With 8 MiB block cache, wide throughput changed by −0.18% and hot
throughput by −0.24%. The wide p99 changed from 11.209 to 11.250 µs,
and hot p99 was 0.542 µs in both. With cache disabled, both throughput
changes were within 0.03%. Cache hits, misses and retained bytes matched
across builds in every phase. The small changes in log-backed controls
offer no evidence of improved baseline throughput.

The first series verified 16,777,216 timed session reads and 1,920,000
example reads including warmup. A separate series forced compiler
inlining of BlockCursor::find. Its inline snapshot and transaction
medians fell 9.47% and 11.93% against its own baseline, but one cycle
had 26.32% slower inline snapshots. We left inlining to the compiler.
These warm embedded workloads do not quantify the Linux 64 MiB
random-read gap, server latency or production cost.

## Reproduce

Export each revision separately. Append the existing
[session probe](../2026-12-12-inline-sessions/probe.rs) to
src/checkpoint_store/tests/inline_values.rs in both scratch exports.
The measured candidate preceded one additional test for truncated entries.
Use CARGO_INCREMENTAL=0 in each export and separate target directories.

```sh
cargo test --release --lib --locked --offline --no-run -j 4 --message-format=json > build.jsonl
cargo build --release --example economy_index_bench --locked --offline -j 4
```

Copy the library test executables identified by build.jsonl to base.test
and new.test and the release examples to base.bench and new.bench in
an empty scratch directory. Copy run.py and analyze.py there.

```sh
python3 run.py > paired.jsonl
python3 analyze.py
```

For the separate [forced run](paired2.jsonl) add `#[inline(always)]`
to BlockCursor::find, rebuild the candidate, use inline in place of new
in the driver and binary names, and run in another empty directory.
Save output as paired2.jsonl and use `python3 analyze.py --forced`.

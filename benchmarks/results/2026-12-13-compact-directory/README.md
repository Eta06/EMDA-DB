# Checkpoint directory on macOS arm64

Compared 7740a261 with the engine change in this commit. A retained block
descriptor shrinks from 56 to 48 bytes. Its prefix starts at a directly
stored position so directory searches can avoid reading the preceding
descriptor. Only the in-memory block start is narrowed. The last block can
end above 4 GiB. Checkpoint format, reader defaults and checksums are unchanged.

## Medians across eight processes per arm

Each pair goes from baseline to candidate. Directory KiB includes allocated
prefix and landmark capacity. RSS is the peak for the whole process.

| Value location | Target KiB | Blocks | Directory KiB | Peak RSS KiB | Wide GET/s | Hot GET/s |
|---|---:|---:|---:|---:|---:|---:|
| Log | 32 | 1,039 | 217 → 209 | 12,032 → 12,016 | 114,905 → 115,002 | 1,950,427 → 1,969,517 |
| Log | 4 | 8,334 | 848 → 781 | 13,152 → 13,024 | 492,942 → 496,260 | 2,054,033 → 2,103,396 |
| Inline | 32 | 2,995 | 359 → 335 | 12,168 → 12,224 | 98,253 → 98,363 | 3,883,138 → 3,986,132 |
| Inline | 4 | 24,391 | 2,403 → 2,151 | 14,520 → 14,144 | 514,936 → 520,902 | 4,373,698 → 4,710,041 |

The largest directory saved 252 KiB and hot throughput rose 7.69%.
Default log-backed 32 KiB reads changed little (+0.09% wide, +0.98% hot).
RSS increased 56 KiB for inline 32 KiB. Whole-process CPU medians changed
by less than 0.3% throughout. These small timing differences may include
host noise. This embedded test covers warm successful lookups on one Mac.
It gives no Linux memory-pressure, server or write-throughput result.
The 4 KiB probe uses the existing size target without page alignment.

## Reproduction

Build each revision with Rust 1.100.0 using
`CARGO_INCREMENTAL=0 cargo build --release --offline --locked --example economy_index_bench -j4`.
Copy the executables as base and new into an empty private directory alongside
the two scripts. Run there with Python 3.15 on macOS.

```sh
python3.15 measure.py > results.jsonl
python3.15 analyze.py
```

Measured SHA-256 digests

- base `f61b2c930e6e65b2fbfe77ef045f72deccc2b09100f94b6c2a04ce6168ae3492`
- new `f5a3df13ac4fccbf63962ec91d4470e3487bc03d1d796dd2464fce0885ab7c4a`

After measurement the compile-time bound was moved inside its assertion
to avoid a Rust 1.85 warning and the boundary test expression was updated.
The recorded run reused the same two stores prepared by the baseline in
an earlier offset-only experiment. The script includes fresh setup.
Both have one million 16-byte keys with 64-byte repeating test values.
The inline store was reclaimed before measurement.

Each group uses the read command for directory sizes and four ABBA cycles
of cache-read with an 8 MiB cache. Each process verifies 20,000 warmup reads,
repeats that wide sequence, then reads 20,000 times across 64 hot keys.
All 3,840,000 reads matched expected values. The analyzer checks phase order,
counts, cache hits, misses and occupied bytes. CPU and RSS include open and
all three phases. The phase rates exclude open.

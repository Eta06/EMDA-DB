# Economy delta readback comparison

The new comparison borrows each key from its authenticated block while
checking a staged file or reopening a small run. The previous stream
materialized a vector of entries per block and a box per key. For a run
of 16,384 nine-byte keys this removes 16,384 key copies (144 KiB of key
payload over the traversal). That is a count from the code and input,
not a measurement of peak memory. Both paths still allocate a block
buffer and build the same Bloom filter.

## Repeat after the test suites finished

| Entries | Key bytes | Owned µs | Borrowed µs | Paired reduction | Faster pairs |
|---:|---:|---:|---:|---:|---:|
| 1,024 | 9 | 49.0 | 37.2 | 24.1% | 16/16 |
| 16,384 | 9 | 830.9 | 633.1 | 23.7% | 16/16 |
| 4,096 | 256 | 1,592.3 | 1,520.4 | 4.6% | 14/16 |

[Repeat samples](repeat.log) used the same executable with newly
generated files. Absolute times varied considerably with host load.
For 16,384 short keys the difference between these medians is about
0.20 ms, small compared with replaying a 64 MiB log.

## First run with concurrent tests

| Entries | Key bytes | Owned µs | Borrowed µs | Paired reduction | Faster pairs |
|---:|---:|---:|---:|---:|---:|
| 1,024 | 9 | 432.6 | 335.7 | 21.6% | 16/16 |
| 16,384 | 9 | 1,054.7 | 782.3 | 23.9% | 16/16 |
| 4,096 | 256 | 2,807.0 | 2,595.6 | 3.6% | 12/16 |

The debug delta suite was running concurrently. Compare arms within
each row only. The different fixtures ran at different times.

## Method

macOS 27.0 arm64, rustc 1.100.0. One optimized test binary includes
the owned comparison loop from 04342dd4 and the new borrowed comparison.
A quarter of the entries are tombstones. Each pair uses the same local
file, alternating which arm runs first. Two warmup pairs precede 16
recorded pairs per fixture. Opening the file and comparing filter bits
are outside the timer. Block reads, verification, ordered comparison
against an Arc-keyed map and building the filter are inside. Both arms
must match every entry and produce identical filter bits.

Columns show separate medians and the median of 100 × (1 − borrowed/owned)
within pairs. The measurements exclude log replay, sync, networking and
the rest of publication. They do not establish a durable write speedup.

To reproduce from a clean disposable copy of this revision, run

```sh
b=benchmarks/results/2026-12-14-delta-readback
cat "$b/probe.rs" >> src/checkpoint_store/delta_blocks/tests.rs
cargo test --locked --release --lib -- --exact \
  checkpoint_store::delta_blocks::tests::compare_readback_probe \
  --nocapture --test-threads=1 > trial.txt
sed -n 's/^.*sample /sample /p' trial.txt > trial.log
python3 "$b/stats.py" trial.log
```

Each sample gives count, key width, pair number, borrowed flag and elapsed
nanoseconds. [First run](samples.log).

# Point GET on a warm delta run

The old reader verified a block and built an owned list of entries to
find a single key. The new reader borrows key slices and keeps only the
matching location. It checks the digest, every entry and the final count
even after finding the key. A malformed later entry invalidates the read.

Mac arm64, Rust 1.100.0, embedded, one reader, no memory cap. The two
release builds use sources at `0a8d7986` with only
`src/checkpoint_store/delta_blocks.rs` replaced for the candidate.
Both read the same 16,000 keys (16 bytes each, 64-byte values) in one
published run, with an empty base and overlay. A fresh process checks all
keys once before measuring 100,000 deterministic pseudorandom hits.
The driver checks every result. Throughput includes validation. Latencies
measure the GET call only. [Raw output and binary hashes](results.txt).

| Pair | GET/s before → after | p50 µs before → after | p99 µs before → after |
|---|---:|---:|---:|
| 1 | 264,694 → 401,993 | 3.667 → 2.417 | 4.500 → 2.834 |
| 2 | 261,836 → 404,796 | 3.708 → 2.416 | 4.500 → 2.792 |
| 3 | 264,469 → 405,187 | 3.708 → 2.416 | 4.333 → 2.791 |

The improvement was 52–55% in this warm run-hit workload. It does not
establish an improvement for a base-only store, a cold disk, missing keys
filtered by Bloom, or TLS traffic.

Copy [probe.rs](probe.rs) to `examples/delta_probe.rs` in each disposable
export. Build with `cargo build --release --locked --example delta_probe`.
Save the executables as before and after, then from a fresh directory run

```sh
./before prepare fixture
for variant in before after after before before after; do
    "./$variant" read fixture
done
```

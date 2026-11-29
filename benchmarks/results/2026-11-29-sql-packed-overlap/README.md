# Four SQL readers racing a durable writer

Source `12f10008830769d12fe4c5aa71764ab03ba81084`. One release binary
runs ordinary EMDA, opt-in packed EMDA, and bundled SQLite 3.49.1.
Each mode runs six fresh-process trials in rotated order on Apple M6
macOS and Raspberry Pi 5 ext4/NVMe. The Pi trials use all four CPUs on
the shared host.

The fixture seeds 12,500 rows, keeping five potential snapshots under the
ordinary store's 65,536-key aggregate limit. A start barrier releases
four prepared filters and one atomic write of 32 distinct rows.
Each run commits 72 batches. The harness times each call separately
and includes a read in overlap statistics only if its measured call
interval intersects the write's interval. Each successful overlapping
read must report the complete old or new aggregate. A conflicting EMDA
read is counted as a conflict with its own latency. No operation is
retried. A separate read after the wave verifies the new aggregate
before starting the next write. That read is timed and summarized
separately.

SQLite uses WAL with synchronous FULL, fullfsync on macOS, its default
automatic checkpoint interval, no mmap, an 8 MiB page cache per
connection, four read connections and one writer connection. Its
read snapshots can return old committed values even if a concurrent
write completes. EMDA validates its read set and can reject an
otherwise complete snapshot if the observed range changed. This
difference informs the interpretation of conflicts.

Every run closes and reopens the store and checks all 2,304 acknowledged
changes. Packed runs additionally check that projection publication
occurs twice, at batches 33 and 66, and that reopening authenticates and
reattaches the same artifact without changing its bytes.

| Host | Mode | Overlapping attempts | Conflicts | Successful read p50 / p95 (ms) | Durable write p50 / p95 (ms) | Post-write read p95 (ms) | CPU (s) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| macOS | Ordinary EMDA | 1,728 | 880 | 2.993 / 4.307 | 4.059 / 4.905 | 1.617 | 1.221 | 15.54 |
| macOS | Packed EMDA | 1,728 | 0 | 0.403 / 0.529 | 4.158 / 5.108 | 0.872 | 0.257 | 12.98 |
| macOS | SQLite | 1,728 | 0 | 0.651 / 1.140 | 3.164 / 3.987 | 0.914 | 0.249 | 5.20 |
| Pi NVMe | Ordinary EMDA | 1,718 | 302 | 3.520 / 5.188 | 4.790 / 6.595 | 4.364 | 1.537 | 15.72 |
| Pi NVMe | Packed EMDA | 1,645 | 2 | 0.361 / 0.417 | 1.441 / 2.186 | 0.837 | 0.281 | 15.72 |
| Pi NVMe | SQLite | 1,728 | 0 | 0.789 / 1.571 | 1.331 / 1.995 | 0.730 | 0.303 | 15.47 |

All successful overlapping reads in these trials returned the complete
previous aggregate. On Pi, 10 ordinary and 83 packed calls did not
overlap and are excluded from the read timing and conflict columns.
All of those calls also passed the same snapshot check. CPU and peak RSS
are whole-process medians across the six rotated runs.

Packed successful read p95 was 53.5% below SQLite on macOS and 73.5%
below it on Pi. SQLite led durable write p95 on both hosts. The two
overlapping packed conflicts on Pi took 5.335 and 6.187 ms. The packed
post-write read on the 12 publication waves per host had a median of
13.697 ms on macOS and 4.814 ms on Pi. These are publication-wave
statistics. The harness checks for the replacement after the whole
wave, including the post-write read.

Formatting, Clippy and the Rust 1.85 example check passed locally.
The three serial modes and two post-commit concurrent modes also
completed with their original sample counts. A Linux release build
verified the same overlapping fixture on ext4/NVMe.

## Reproduction

Build the [release example](../../../examples/sql_packed_mixed_bench.rs)
with `cargo build --release --locked --features packed-sql --example sql_packed_mixed_bench`.
Extract the [runner and raw samples](raw-results.tar.gz) and run
`python3 measure.py /path/to/sql_packed_mixed_bench /path/to/output-directory`.
Create the output directory first. On Pi set TMPDIR to the ext4/NVMe
volume and run with taskset CPUs 0–3.

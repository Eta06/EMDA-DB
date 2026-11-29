# Four concurrent readers sharing one packed refresh

Baseline engine `fa9031fbe88de8f7b1c0c14e3357c5c585970c75` and the engine
with shared refresh `2f01f9e77f7c3ddd4f77b693365c9cfd17ffb208` used the
same fixed benchmark source at `bf0d37d7`. The runner rejects matching
baseline and candidate binary hashes.

Each run seeds 15,000 rows. A writer commits 32 distinct updates in a
single transaction. Four threads share one SQL handle and execute the
same prepared aggregate filter after the commit. The harness waits for
all four checked results before starting the next write. It repeats
this sequence 72 times and verifies the last aggregate after reopen.
Packed runs verify that the published artifact reattaches without
rewriting it. They detect each publication by the replaced file's
inode after the wave. The file changes on waves 33 and 66.

Each mode ran in six rotated processes per host, giving 432 waves and
1,728 verified reads per mode. The 15,000-row fixture accommodates
four simultaneous transactions within the ordinary store's aggregate
snapshot budget of 65,536 keys. A 50,000-row version hit that limit.
The fixture keeps the existing admission caps. Its throughput
observations apply to four readers issued together after each write.
A separate correctness test overlaps readers with an atomic writer.

The first reader to refresh a stale projection validates the result
before installing the cache entry. Other readers can reuse that entry
when their snapshots match. A reader with an already matching snapshot
bypasses the refresh lock. The lock is released before durable file
publication. The publishing query still waits for the file sync itself.

| Host | Mode | Regular filter p50 / p95 (ms) | Regular slowest reader p95 (ms) | Rollover slowest reader p50 / max (ms) | Write p95 (ms) | CPU (s) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| macOS | Ordinary | 4.715 / 7.097 | 7.217 | — | 4.590 | 1.273 | 13.28 |
| macOS | Packed before | 1.850 / 5.823 | 6.043 | 10.663 / 14.304 | 5.006 | 0.737 | 14.73 |
| macOS | Packed after | 0.541 / 0.964 | 0.997 | 9.735 / 14.413 | 4.740 | 0.158 | 13.43 |
| Pi NVMe | Ordinary | 4.339 / 8.210 | 10.079 | — | 2.052 | 1.358 | 25.89 |
| Pi NVMe | Packed before | 3.415 / 5.434 | 5.509 | 5.575 / 8.100 | 1.678 | 1.036 | 25.89 |
| Pi NVMe | Packed after | 1.022 / 1.301 | 1.611 | 5.423 / 5.786 | 1.905 | 0.306 | 25.89 |

Regular metrics exclude the two publication waves per process in packed
mode. A slowest-reader observation is the highest query latency in a
wave. CPU and RSS are whole-process medians, including setup and reopen.
On the Pi the runner used all four CPUs and ext4/NVMe on a shared host.

The shared refresh reduced individual regular filter p95 by 83.5%
on macOS and 76.1% on the Pi. Whole-process CPU fell on both hosts.
Rollover remained visible. Mac rollover maximum increased from
14.304 to 14.413 ms. Pi write p95 increased from 1.678 to 1.905 ms
in the rotated measurement.

Ten packed tests and 53 neighboring server, TLS, and SQL tests passed
locally. The overlap test was also repeated 20 times with 960 read
attempts racing atomic writes. Each result represented the state before
or after the complete write, or reported a transaction conflict.
Formatting, Clippy and the Rust 1.85 example check passed.

## Reproduction

Copy the example source at `bf0d37d7` over the baseline and candidate
checkouts. Build each separately with
`cargo build --release --locked --features packed-sql --example sql_packed_mixed_bench`.
Extract the [runner, raw samples and overlap test logs](raw-results.tar.gz)
and run `python3 measure.py /path/to/baseline /path/to/candidate`
in an empty output directory containing the runner. On the Pi set
TMPDIR to the ext4/NVMe filesystem and run with taskset CPUs 0–3.

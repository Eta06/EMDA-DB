# Cold record-log analytical reads on Raspberry Pi 5

The release benchmark used Raspberry Pi 5, Linux 6.12, NVMe with ext4,
and CPUs 0–1. The engine source was `1eb6ceea`. The archive contains
the benchmark-only patch and the verified source and binary hashes.
Three independent fixtures at each size contained 15,000 or 50,000
events and 64 lookup rows. Every query checked the expected results.

The Linux `--compare-log-cache` mode leaves the store open. It requests
`POSIX_FADV_DONTNEED` on that fixture's `records.log` before the cold
query, then repeats the query with the resulting page cache. It reads
Linux process I/O counters outside the timed window. Cold reads fetched
1,642,496 bytes at 15,000 rows and 5,480,448 bytes at 50,000 rows on
every run. All 480 warm queries recorded zero storage read bytes.
The store's open index and in-process state are already available in both
conditions. The measurement covers cold log pages during query execution.

Thirty pairs per case verified 960 timed results across both storage
modes. Each cell shows cold and warm p50/p95 in milliseconds.

| Rows | Store | Query | Cold p50 / p95 | Warm p50 / p95 |
| ---: | --- | --- | ---: | ---: |
| 15,000 | Ordinary | Scan aggregate | 7.430 / 7.915 | 6.821 / 7.292 |
| 15,000 | Ordinary | Filtered aggregate | 7.195 / 7.807 | 6.579 / 6.891 |
| 15,000 | Ordinary | Grouped aggregate | 8.030 / 8.617 | 7.375 / 7.609 |
| 15,000 | Ordinary | Join and group | 14.357 / 15.265 | 13.727 / 14.322 |
| 15,000 | Checkpoint | Scan aggregate | 8.865 / 9.671 | 8.233 / 8.560 |
| 15,000 | Checkpoint | Filtered aggregate | 8.693 / 9.321 | 8.066 / 9.011 |
| 15,000 | Checkpoint | Grouped aggregate | 9.449 / 9.705 | 8.813 / 8.976 |
| 15,000 | Checkpoint | Join and group | 15.961 / 16.550 | 15.326 / 15.881 |
| 50,000 | Ordinary | Scan aggregate | 24.421 / 31.075 | 23.339 / 28.424 |
| 50,000 | Ordinary | Filtered aggregate | 23.775 / 27.458 | 22.513 / 23.585 |
| 50,000 | Ordinary | Grouped aggregate | 26.085 / 27.306 | 25.005 / 26.855 |
| 50,000 | Ordinary | Join and group | 47.486 / 50.380 | 45.779 / 47.688 |
| 50,000 | Checkpoint | Scan aggregate | 28.773 / 29.145 | 27.583 / 30.592 |
| 50,000 | Checkpoint | Filtered aggregate | 28.275 / 28.889 | 27.231 / 27.418 |
| 50,000 | Checkpoint | Grouped aggregate | 30.690 / 32.769 | 29.460 / 32.434 |
| 50,000 | Checkpoint | Join and group | 51.932 / 57.588 | 51.087 / 56.195 |

At 50,000 rows, cold log pages added 0.85–1.71 ms to median latency.
Warm queries still took 22.5–51.1 ms. On this fixture, processing
after the log is cached accounts for most of end-to-end query time.

The resource measurements cover fixture creation, both stores,
cold and warm queries, and cleanup together.

| Rows | Whole-process CPU, ms | Peak RSS, MiB |
| ---: | ---: | ---: |
| 15,000 | 1,732.5 | 10.69 |
| 50,000 | 5,839.6 | 22.31 |

Run the fixture on Linux from a directory on the intended filesystem.

```sh
python3 -m scripts.benchmarks.sql_analytical "$WORK/workload.json"
cargo build --locked --release --example sql_analytical_bench
TMPDIR="$WORK" target/release/examples/sql_analytical_bench \
  "$WORK/workload.json" --compare-log-cache
```

The [raw archive](raw-results.tar.gz) includes both timed manifests,
the paired runner, samples, process resources, and the macOS warm-mode
smoke check. The separate [warm comparison](../2026-11-29-pgrust-analytical/README.md)
includes PostgreSQL and pgrust.

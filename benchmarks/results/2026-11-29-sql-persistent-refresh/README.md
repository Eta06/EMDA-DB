# Automatic refresh of persistent SQL blocks

This isolated prototype performs its first activation using the
[independently digested projection file and validated source prefix](../2026-11-29-sql-persistent-blocks/README.md).
It retains the exact open log handle identity, the last verified byte
boundary and the cumulative suffix operation count. After an ordinary
store commit, a prepared SQL query can verify and read only the newly
appended log range. It resolves changed IDs in the current transaction
and merges replacements and tombstones into the previously held overlay.
An unrelated write advances the boundary and preserves the existing
overlay. The captured prefix is verified again on explicit activation.

The refresh keeps the earlier 1 MiB cumulative suffix and 1,024
changed-ID caps and bounds replay to a 4,096-operation eligible
suffix. A different log handle, incompatible metadata or a cap breach
disables the projection. A query that loses the generation check uses
the canonical path. Reused queries register the canonical row range.
The refresh result replaces the previous cache only after successful
transaction validation and only if no other query has already changed
that cache entry. Existing transaction-local and checkpoint experiments
continue to use their previous access paths.

An internal test inspects the actual cache, so equivalent SQL answers
alone cannot pass it. It verifies boundary advancement after an
unrelated write, updates and tombstones from another SQL handle,
replacement of an existing overlay entry and cache disablement after
an ALTER. The 16 focused SQL integration tests and the internal refresh
test passed. The experiment's library and mixed benchmark passed Clippy
with warnings denied.

## Warm read immediately after a durable commit

All engines start with 50,000 rows. Every timed iteration commits two
row updates in a single durable transaction, then executes a prepared
full scan or filter. The benchmark swaps values between two rows with
the same relevant filter and grouping characteristics. This forces
a previously cached projection to catch up while keeping the expected
aggregate output fixed. Each result is checked. The correctness test
separately covers changes that alter query answers. File publication
and initial activation precede timing. No explicit reload is called
between the measured commits and reads.

The workload rotates all modes across three rounds on Pi and four
rounds on Mac. Each mode runs 30 samples per query per round. The Pi
uses NVMe ext4 and CPUs 0–1. The SQLite WAL is configured with
`synchronous=FULL`, no mmap and an 8 MiB page cache. The two macOS
measurements explicitly check the requested `fullfsync` setting.
EMDA uses its configured ordinary-store commit witness and sync method.
The paired total is calculated from each adjacent measured write and
read and is independent of the separate latency medians.

| Host | Engine | Query | Write p50 / p95 (ms) | Read p50 / p95 (ms) | Paired total p50 / p95 (ms) |
| --- | --- | --- | ---: | ---: | ---: |
| Mac | normal | scan | 3.812 / 4.389 | 3.089 / 3.625 | 6.866 / 7.949 |
| Mac | normal | filter | 3.936 / 4.417 | 2.395 / 2.858 | 6.064 / 7.073 |
| Mac | packed | scan | 3.845 / 4.219 | 1.030 / 1.388 | 4.943 / 5.158 |
| Mac | packed | filter | 3.869 / 4.159 | 1.015 / 1.274 | 4.907 / 5.151 |
| Mac | sqlite | scan | 0.054 / 0.084 | 1.395 / 2.070 | 1.452 / 2.131 |
| Mac | sqlite | filter | 0.045 / 0.055 | 0.708 / 0.760 | 0.754 / 0.808 |
| Mac | sqlite-fullfsync | scan | 3.499 / 4.148 | 1.522 / 2.875 | 5.008 / 6.777 |
| Mac | sqlite-fullfsync | filter | 3.390 / 3.959 | 1.382 / 2.249 | 4.939 / 5.886 |
| Pi | normal | scan | 1.215 / 3.500 | 9.249 / 10.877 | 10.436 / 14.634 |
| Pi | normal | filter | 1.204 / 1.422 | 8.720 / 10.153 | 9.950 / 11.631 |
| Pi | packed | scan | 1.084 / 1.151 | 2.470 / 2.510 | 3.554 / 3.640 |
| Pi | packed | filter | 1.090 / 1.139 | 1.487 / 1.517 | 2.583 / 2.640 |
| Pi | sqlite | scan | 1.143 / 1.197 | 5.841 / 5.974 | 6.990 / 7.119 |
| Pi | sqlite | filter | 1.146 / 1.355 | 2.958 / 3.121 | 4.104 / 4.416 |

On Pi the complete refresh benchmark, including setup, used 0.562 s
of median process CPU versus 1.040 s for the existing EMDA path and
0.312 s for SQLite. All three process RSS medians were 17.25 MiB.
On Mac, existing and packed EMDA used 0.455 and 0.403 s of median CPU,
and 13.12 and 13.31 MiB of peak RSS. SQLite used approximately 0.1 s
of process CPU and 4.4 MiB of peak RSS in both macOS settings.

The experiment covers opted-in persistent projections on witnessed
ordinary stores with supported numeric tables. The first activation,
the separate projection digest, recovery-stage fault qualification,
the finite refresh window, and admission for broader SQL schemas
remain part of production integration. The engine's default SQL path
does not include the experimental patches.

## Reproduction

Apply `auto-refresh.patch` to `2193f92e` and build
`cargo build --locked --release --example sql_packed_mixed`.
From the source directory, set `PYTHONPATH=.` and invoke the archived
`measure.py` with the example binary path and a work directory. Append
`normal packed sqlite sqlite-fullfsync` on Mac for the four-mode suite.
The Mac-only benchmark mode was added after the Linux build. The
engine sources and the three Linux benchmark modes are the same.
Run `python3 summarize.py .` on the extracted archive to validate
trial counts and regenerate the table and resources.

[Download the patch and raw results](raw-results.tar.gz).

# SQLite scan anatomy and compact EMDA rows

## Where the bytes go

The same 50,000 event rows occupy 166 leaf pages and one interior page in
SQLite 3.49.1, or 684,032 bytes for the events table including page overhead.
Its records contain ordered values and type numbers. The table B-tree
supplies the integer primary key. In the filter query's actual bytecode,
the first comparison skips the boolean load for rows below the threshold,
and failed predicates skip both aggregate steps. The full-scan bytecode
reads the value column and applies three aggregates. The exact bytecode and
page counts are in the evidence archive. [SQLite file format](https://www.sqlite.org/fileformat2.html) · [SQLite bytecode engine](https://www.sqlite.org/opcode.html)

The EMDA event rows account for 2,316,832 bytes of JSON payload. Their
42-byte keys and 21-byte nested log frames account for another 3,150,000
bytes before batch envelopes, catalog, or lookup records. The two
prototypes encode booleans in the field header and signed integers as
variable-length binary values. They keep names on each row so a schema
change can still read old rows. For this fixture the payload falls to
1,338,608 bytes. A compact row on its own leaves the repeated keys and
frames in place. The second prototype compares short field names and
lengths with one masked load on the typed scan path.

## Compatibility experiment

The prototypes were built against `37d785f8` and operated on disposable
stores. Their format marker distinguishes binary rows from JSON. They use
the normal SQL insert, document index and transaction paths. The reader
checks types, names and framing before passing slots to the executor.
A mixed-format test uses JSON and compact rows in one table, updates a
row, reopens as a checkpoint store, builds a secondary index, and renames
a column before checking the result. The codec test also covers both
integer endpoints and malformed input. Thirty-six targeted SQL tests
and the codec test passed on macOS, along with library Clippy.

The default writer keeps emitting JSON. The experimental writer bypasses
rolling-version negotiation, so an older binary can fail when reading a
new binary row. The archive holds patches for reproduction. Shipping a
new format requires a version-aware write gate and recovery and upgrade
coverage.

## Matched SQL results

The ordinary Pi scan and filter medians improved by 15.6% and 16.6% on
cold NVMe, and by 9.2% and 9.8% from warm cache. Checkpoint improved in
both conditions. On macOS, ordinary filter improved 11.7% and scan
increased 0.8%. The first prototype had increased ordinary macOS scan
12.2%. SQLite leads every scan and filter median in the matched SQL
runs.

| Host | Store | Cache | Query | Baseline p50 / p95 (ms) | Second prototype p50 / p95 (ms) | SQLite p50 / p95 (ms) |
| --- | --- | --- | --- | ---: | ---: | ---: |
| Pi | Ordinary | Cold | Scan | 12.933 / 13.074 | 10.912 / 11.066 | 6.336 / 6.641 |
| Pi | Ordinary | Cold | Filter | 12.865 / 15.078 | 10.724 / 10.812 | 3.618 / 3.926 |
| Pi | Ordinary | Warm | Scan | 9.418 / 9.554 | 8.548 / 8.734 | 5.746 / 5.958 |
| Pi | Ordinary | Warm | Filter | 9.013 / 10.874 | 8.132 / 8.216 | 2.946 / 3.179 |
| Pi | Checkpoint | Cold | Scan | 16.841 / 16.981 | 15.299 / 17.028 | 6.336 / 6.641 |
| Pi | Checkpoint | Cold | Filter | 16.575 / 16.967 | 14.854 / 16.737 | 3.618 / 3.926 |
| Pi | Checkpoint | Warm | Scan | 14.179 / 14.400 | 13.447 / 15.018 | 5.746 / 5.958 |
| Pi | Checkpoint | Warm | Filter | 13.575 / 14.068 | 12.710 / 14.240 | 2.946 / 3.179 |
| Mac | Ordinary | Warm | Scan | 2.009 / 4.490 | 2.025 / 4.610 | 1.276 / 2.337 |
| Mac | Ordinary | Warm | Filter | 1.728 / 2.052 | 1.525 / 1.833 | 0.732 / 0.809 |
| Mac | Checkpoint | Warm | Scan | 2.590 / 3.453 | 2.291 / 3.615 | 1.276 / 2.337 |
| Mac | Checkpoint | Warm | Filter | 2.463 / 3.273 | 2.239 / 2.351 | 0.732 / 0.809 |

Each version and host ran separately with three rotated rounds, 30
verified samples per round and case, and 50,000 event rows plus 64
lookup rows. Every cold Pi sample recorded physical reads. Every
paired warm sample recorded zero physical reads. The median cold read
per query was 5,480,448 bytes at baseline, 4,501,504 bytes for either
prototype, and 692,224 bytes for SQLite. The prototype's CPU and peak
RSS include fixture creation and verification.

| Host | Baseline CPU | Second prototype CPU | Baseline peak RSS | Second prototype peak RSS |
| --- | ---: | ---: | ---: | ---: |
| Pi | 9.203 s | 8.668 s | 19.62 MiB | 20.70 MiB |
| Mac | 1.094 s | 0.955 s | 32.95 MiB | 33.11 MiB |

## Store-level block probe

A separate probe writes 49 blocks into the ordinary EMDA store. It uses
durable puts and the existing checked range scan. Each block derives
row IDs from its first ID and packs the other three columns into two
16-bit arrays and a boolean bitmap. It checks the entire row count
and the expected aggregates for both queries on every sample. The
resulting log occupies 207,601 bytes.

| Pi, median of three run medians | Cold p50 (ms) | Warm p50 (ms) | Cold bytes |
| --- | ---: | ---: | ---: |
| Scan | 0.6042 | 0.0728 | 208,896 |
| Filter | 0.6610 | 0.1285 | 208,896 |

Each run uses 30 samples per query. These are Store-level measurements.
The probe uses a fixed test schema, immutable data during scans and
specialized Rust aggregate loops. SQL planning, arbitrary types,
transactional updates, and checkpoint overlay handling are outside
this probe. Its timings establish a storage-layout experiment, not a
SQL benchmark result.

The next engine experiment can build on the retained-base block reader's
independent binding and touched-block verification. A SQL scan would need
to read blocks from a pinned generation, merge ordered committed and
staged changes through the same snapshot, and preserve row limits and
conflict checks. The matched SQL benchmark should then be repeated with
write and recovery controls.

## Reproduction

[Download source patches, raw rounds, and probes](raw-results.tar.gz).
Run `python3 summarize.py .` in the extracted directory to verify the
cache counters and regenerate the full comparison. `row_sizes.py`
reproduces the payload and frame accounting. `sqlite-analysis.c`
builds with the bundled SQLite 3.49.1 amalgamation and the
`SQLITE_ENABLE_DBSTAT_VTAB` and `SQLITE_ENABLE_EXPLAIN_COMMENTS` defines.
Copy `packed_scan.rs` under `examples/` at the baseline revision to run
the Store-level probe. Use a fresh disposable store path on every run.

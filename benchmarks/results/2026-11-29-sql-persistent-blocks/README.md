# Persistent packed SQL scans with a checked log suffix

The isolated prototype writes numeric SQL blocks to a separate,
rebuildable file. It captures rows through the existing SQL visitor
and read-set transaction. A witnessed ordinary-store snapshot pins the
canonical log prefix. The file records the prefix length and its
SHA-256. Publication synchronizes a private stage, publishes it at a new
path without overwriting an existing file, and synchronizes the parent.
The caller retains an independent digest of the complete file.

Activation checks the file against that trusted digest, and checks
the canonical log prefix before reading post-publication changes.
It validates the suffix using the existing record reader and resolves
affected IDs in the normal transaction. The read path merges inserts,
replacements and tombstones in primary-key order before applying the
ordinary SQL filter and aggregate. Reused reads register the same
canonical range with conflict validation. The final executable uses
normal prepared autocommit SQL requests after reopening the store.

The prototype can reattach the same file after more writes. An
intervening write makes the attached instance ineligible until it is
reactivated. A table catalog or collection metadata change, a rewritten
prefix, or a suffix beyond the 1 MiB byte limit prevents activation.
The experiment also bounds log prefix size at 64 MiB, suffix operations
at 4,096, and changed IDs at 1,024. This is an explicit prototype for
witnessed ordinary stores. Persistent plaintext projections are refused
for encrypted logs. The default engine does not contain these patches.

Activation reads the covered log prefix to verify its digest. It
decodes and checks the appended records and live values affected by the
suffix. It therefore avoids rebuilding all packed rows, while its
verification I/O still grows with the retained prefix length. The
release decision needs an independently maintained proof for cheaper
activation and incremental refresh, plus durability and write-side
acceptance testing.

## Correctness evidence

The tests exercised reopen with staged inserts, updates and deletions,
further writes and reactivation of the same file, ordered queries and
aggregates, concurrent readers, and conflicts. A fresh child process
received the trusted digest separately and observed a post-publication
update through the packed SQL path. A changed schema, a different
store's prefix, an oversized suffix, a missing file, and truncated
or corrupted bytes were refused. Creating the same destination a
second time preserved the first file. These are process and simulated
file checks. Physical power interruption during publication was not
measured. The focused SQL oracle and aggregate tests, library and
example Clippy, formatting, and Rust 1.85 library check passed.

## Reopen benchmark

The fixture seeds 50,000 event rows and 64 lookup rows. It publishes
the derived file, then commits a batch of 256 updates, one delete, and
one insert. The updates exchange values within identical filter and
group membership. The insert and delete move one event to a new ID
with the same aggregate inputs. The canonical control commits the same
batch and reopens. These changes leave the expected aggregate results
fixed, while the independent correctness tests check changes that
alter query outputs.

Mac and Raspberry Pi each ran three rotated rounds with 90 samples
per query and cache condition. SQLite 3.49.1 uses the same expected
results. Joins continue to use the canonical source.

| Host | Cache | Query | Existing EMDA p50 / p95 (ms) | Packed EMDA p50 / p95 (ms) | SQLite p50 / p95 (ms) |
| --- | --- | --- | ---: | ---: | ---: |
| mac | warm | scan | 2.076 / 3.369 | 0.647 / 0.775 | 1.203 / 1.243 |
| mac | warm | filter | 1.646 / 1.908 | 0.337 / 0.378 | 0.727 / 0.770 |
| mac | warm | group | 1.959 / 2.072 | 0.547 / 0.592 | 3.297 / 3.394 |
| mac | warm | join_group | 2.646 / 2.735 | 2.645 / 2.828 | 3.857 / 3.934 |
| mac | warm | reverse_join_group | 2.420 / 2.503 | 2.431 / 2.561 | 3.858 / 3.971 |
| pi | cold | scan | 13.241 / 13.745 | 3.122 / 3.195 | 6.327 / 6.493 |
| pi | cold | filter | 13.265 / 14.455 | 2.134 / 2.228 | 3.611 / 3.758 |
| pi | cold | group | 13.594 / 22.436 | 3.493 / 3.616 | 15.190 / 16.939 |
| pi | cold | join_group | 15.719 / 16.326 | 15.733 / 18.353 | 17.349 / 18.127 |
| pi | cold | reverse_join_group | 18.377 / 18.712 | 18.426 / 19.381 | 17.347 / 18.819 |
| pi | warm | scan | 9.205 / 9.841 | 2.487 / 2.523 | 5.749 / 5.852 |
| pi | warm | filter | 8.943 / 10.278 | 1.499 / 1.545 | 2.951 / 3.018 |
| pi | warm | group | 10.181 / 15.758 | 2.854 / 2.953 | 14.497 / 16.063 |
| pi | warm | join_group | 13.597 / 14.367 | 13.758 / 15.784 | 16.543 / 17.447 |
| pi | warm | reverse_join_group | 14.898 / 15.213 | 15.069 / 17.309 | 16.563 / 17.880 |

On Pi NVMe the existing scan and filter take 5,509,120 physical bytes
per cold request. The packed route takes 192,512 bytes and SQLite
takes 692,224. All paired warm samples read zero storage bytes.
For the complete Pi benchmark process, including fixture setup and
canonical join controls, EMDA CPU changed from 9.079 to 7.673 seconds
and peak RSS changed from 22.22 to 21.72 MiB.

| Preparation stage | Mac median | Pi median |
| --- | ---: | ---: |
| Publish the 157,386-byte file | 28.551 ms | 21.235 ms |
| Open the ordinary store again | 23.728 ms | 43.043 ms |
| Validate and attach the file and suffix | 4.113 ms | 6.104 ms |

Opening the store on Pi took 43.015 ms in the canonical control.
For an existing projection file, activation plus one cold filter is
about 8.238 ms after the normal open. On the same reopened generation,
the median cold-filter difference against SQLite would amortize
activation at about five filters. This is an estimate from separate
medians. It excludes the original file publication and does not model
a continuously changing workload.

## Reproduction

The archived prototype patch applies to `7abc5a43`. The benchmark
uses the default features. The patch also includes the standalone
`encrypted-backup` feature wiring needed by the encrypted-source
guard test. The archived tests check the numeric ranges, reopen,
log-suffix merge, and digest decisions. Build the locked release
`sql_analytical_bench` example and name the binary `bench` alongside
the experiment's `source` directory. `measure.sh` runs the matched
suites. On Linux add `--compare-log-cache --cpus 0-1` for the measured
Pi cache conditions. From the archive, `python3 summarize.py .`
validates samples and reproduces the table and resources.

[Download the implementation patch and raw evidence](raw-results.tar.gz).

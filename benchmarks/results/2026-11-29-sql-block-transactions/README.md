# SQL scans over transaction-local numeric blocks

An isolated engine prototype attaches a packed projection to a real
multi-statement SQL transaction. The preparation step reads the table
through the ordinary checked SQL row visitor. It captures the exact row
keys, observes the normal read set, and writes blocks to a private
temporary file. Each block has a checked length and CRC held in the
transaction's memory. There are at most 1,024 rows per block and 16 MiB
of encoded data per projection.

The prototype admits tables with non-null integer and boolean columns
and a scalar integer primary key. Each block chooses the narrowest
signed integer width per column, packs boolean bits, and stores a
contiguous primary-key run using its start. Noncontiguous primary keys
retain every value. The borrowed-row SQL executor reads checked slots
for unbounded full scans. The same filter, aggregate, grouping, bounds,
and result code runs after that point. Ordered range scans, indexed
reads and joins still use existing access paths.

A staged SQL mutation discards the projection before executing. At
transaction completion the existing substrate still checks the observed
range for conflicting writes. The integration test runs on both the
ordinary and checkpoint stores. It checks extreme and noncontiguous
integer keys, aggregate and projected results, predicates, a limited
result, staged updates and a concurrent insert that triggers a conflict.
A second test verifies that a changed block fails its checksum before
yielding a row.

Both EMDA modes run in the same benchmark binary. One builds the block
projection and one keeps the regular transaction scan. The setup and
transaction-completion times are recorded separately from query latency.
The SQLite fixture uses the same selected aggregates and verified results
via a prepared statement. It does not share the EMDA projection build or
read-set validation model. First-use latency includes the EMDA projection
build. The table is repeat-read within one transaction to measure reuse.

This experiment leaves the production storage format and APIs unchanged.
The private file is discarded when its transaction ends. Making the
result usable across transactions requires a durable source binding,
safe publication, and a pinned view that merges updates and tombstones
without bypassing the normal conflict and admission checks.

## Reuse across ordinary-store transactions

The follow-up prototype builds one projection with a normal read-set
transaction and publishes a reference to it only after successful
validation. A prepared query can borrow that file from a different
transaction when its captured store generation and log identity match.
It records the table's full row range before using the block reader.
The preparation and every reuse therefore participate in the normal
conflict checks. Positional reads have independent offsets. Changes
from a different SQL handle caused later reads to fall back to the
canonical data. A separate check verified concurrent positional reads
from three callers.

Reusing the file across transactions removes per-transaction rebuilds.
In this conservative version any committed store write invalidates
eligibility, including writes to an unrelated table. Access through other
store backends still uses the normal read path. The cache lives only in
the SQL database object and disappears on reopen. The final engine path
still needs finer invalidation or a checked base-plus-suffix merge,
retained-file recovery, and write-side acceptance measurements.

## Matched results

Each suite rotates the baseline, projection, and SQLite processes over
three rounds. It checks 30 samples per query and round against the
independent fixture, giving 90 samples per cell. All runs use
50,000 event rows and 64 lookup rows. The Pi uses ext4 on NVMe and
CPUs 0–1. Every paired warm sample reports zero physical reads.
The bound covers the same SQL visits in both EMDA modes, and the
joins serve as controls outside the projection path.

For separately measured warm autocommit readers on macOS, the fixture
uses 20,000 rows to fit three active snapshots under the existing
65,536-key aggregate limit. The 50,000-row concurrent attempt was
rejected under that limit. Each run checks 150 results. The median of
three run throughputs is 2,180.6 queries/s on the existing path and
12,340.4 queries/s with a prepared projection. The median run p95 is
2.2161 ms versus 0.2881 ms. This concurrency control compares EMDA
with and without the projection, without a SQLite concurrency run.

For the matched Pi autocommit scan and filter, the canonical path reads
5,480,448 physical bytes per cold query, the prepared projection path
reads 192,512, and SQLite reads 692,224. Those counts apply specifically
to scan and filter. The joins still use the canonical log. The
autocommit run's median whole-process CPU fell from 9.394 to 7.847 s.
Peak RSS was 21.06 MiB before and 20.91 MiB after. SQLite used 3.561 s
of process CPU and 17.25 MiB of peak RSS on the full fixture.

| Host and scope | Store | Cache | Query | Control p50 / p95 (ms) | Packed p50 / p95 (ms) | SQLite p50 / p95 (ms) |
| --- | --- | --- | --- | ---: | ---: | ---: |
| Mac one transaction | ordinary | warm | scan | 2.299 / 5.035 | 0.817 / 1.206 | 1.199 / 1.252 |
| Mac one transaction | ordinary | warm | filter | 1.625 / 1.751 | 0.458 / 0.572 | 0.703 / 0.745 |
| Mac one transaction | checkpoint | warm | scan | 2.086 / 2.164 | 0.456 / 0.494 | 1.199 / 1.252 |
| Mac one transaction | checkpoint | warm | filter | 1.980 / 2.050 | 0.326 / 0.377 | 0.703 / 0.745 |
| Pi one transaction | ordinary | cold | scan | 13.005 / 13.918 | 3.217 / 3.250 | 6.331 / 6.368 |
| Pi one transaction | ordinary | cold | filter | 12.856 / 12.934 | 2.252 / 2.288 | 3.601 / 3.637 |
| Pi one transaction | ordinary | warm | scan | 9.472 / 10.522 | 2.644 / 2.675 | 5.750 / 5.818 |
| Pi one transaction | ordinary | warm | filter | 8.920 / 9.057 | 1.671 / 1.695 | 2.940 / 2.954 |
| Pi one transaction | checkpoint | cold | scan | 13.304 / 13.871 | 3.245 / 3.315 | 6.331 / 6.368 |
| Pi one transaction | checkpoint | cold | filter | 13.065 / 14.026 | 2.267 / 2.313 | 3.601 / 3.637 |
| Pi one transaction | checkpoint | warm | scan | 10.537 / 11.141 | 2.660 / 2.713 | 5.750 / 5.818 |
| Pi one transaction | checkpoint | warm | filter | 9.979 / 10.967 | 1.676 / 1.709 | 2.940 / 2.954 |
| Mac autocommit | ordinary | warm | scan | 2.558 / 5.364 | 0.780 / 1.030 | 1.201 / 1.244 |
| Mac autocommit | ordinary | warm | filter | 1.619 / 1.785 | 0.356 / 0.401 | 0.699 / 0.738 |
| Pi autocommit | ordinary | cold | scan | 13.007 / 13.109 | 2.645 / 2.854 | 6.382 / 6.411 |
| Pi autocommit | ordinary | cold | filter | 12.882 / 12.946 | 1.735 / 1.790 | 3.605 / 3.633 |
| Pi autocommit | ordinary | warm | scan | 9.493 / 9.619 | 2.063 / 2.168 | 5.818 / 5.832 |
| Pi autocommit | ordinary | warm | filter | 8.957 / 9.097 | 1.160 / 1.198 | 2.946 / 2.970 |

| Host and scope | Store | Packed bytes | Prep median (ms) |
| --- | --- | ---: | ---: |
| Mac one transaction | ordinary | 156,838 | 10.406 |
| Mac one transaction | checkpoint | 156,838 | 4.738 |
| Pi one transaction | ordinary | 156,838 | 12.359 |
| Pi one transaction | checkpoint | 156,838 | 19.101 |
| Mac autocommit | ordinary | 156,838 | 10.780 |
| Pi autocommit | ordinary | 156,838 | 12.390 |

On this Pi, the autocommit projection build takes 12.390 ms. Including
the median cold filter gives an estimated first-use cost of 14.125 ms.
After about two cold filters on the same generation, the fixed build
cost is amortized against the existing EMDA path. Against SQLite,
the same median-based estimate takes about seven cold filters. These
are estimates from independent medians and do not measure a mixed
write workload.

## Reproduction and checks

The three patches apply independently to `0c6af436`. The first
transaction variant validates and reconstructs each packed primary key
again on scan. The second relies on the verified capture and reconstructs
the key only for a row that matches. The reuse variant extends the latter
with ordinary-store generation checks and positional reads. Query
outputs are checked in the executable and the harness validates sample
counts and the Pi cache counters.

The second transaction variant passed the 11 focused SQL tests and the
unit checksum test. The reuse variant passed the three integration
checks and warnings-denied library Clippy. The production source
includes none of the experimental patches.

[Download patches, raw rounds, and verifier scripts](raw-results.tar.gz).
In the extracted directory, `python3 summarize.py .` reproduces all
cells and `python3 report-tables.py .` reproduces the narrower tables
above. The archive includes the optional concurrency harness source
and the compiler's binary fingerprints.

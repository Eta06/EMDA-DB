# Direct-slot flat decoding, hardware short-slice CRC-32, and integer hash tables for analytical SQL

## Diagnosis

Profiling the 50,000-row analytical fixture (`examples/sql_analytical_bench.rs`)
at baseline commit `55fe150574e291479d9ebe609d54ca725daa4505` on Apple Silicon
(`sample`) showed four dominant CPU costs on both `ordinary` and `checkpoint`
backends:

1. **Row decoding and field lookup (~35% CPU)**: each row rebuilt a 224-byte
   `FlatDocument<'_>`, matched JSON field prefixes through libc `memcmp` PLT
   calls, validated UTF-8 through non-inlined `str::from_utf8`, and looked up
   columns by name per expression; additionally `DocumentTransaction` reloaded
   collection metadata and rebuilt `FlatLayout` on every 1,024-row scan page
   (49 times per 50,000-row scan), and `StoreTransaction::visit_admitted`
   copied `last_key_out` on every row.
2. **Short-slice CRC-32 (~18% CPU)**: `crc32fast::hash` ran per-call feature
   detection, alignment preludes, and byte-by-byte loops on ~48-byte log
   payloads (well below its 3-way parallel threshold).
3. **Grouping, filtering, and join dispatch (~25–35% CPU)**:
   `GroupTable` and `JoinAggregate` (`GroupRows`) used `HashMap<u64, Vec<usize>>`
   with double SipHash-1-3 and heap-allocated collision buckets; `PointCache::Integer`
   and `HashBuckets::Integer` used SipHash `HashMap`s; `Executor::extend_batch`
   evaluated join keys across multiple passes and re-checked equality predicates
   already enforced by `Access::Point` / `Access::Hash`; and `filter` evaluated
   simple column predicates through recursive `eval_expr_ref`.
4. **Checkpoint scan overhead (~1.2–1.5 ms on macOS, ~4.5–5.5 ms on Pi 5)**:
   per-key `key >= before` comparisons on every block inside `CheckpointView`,
   small 4 KiB reservation quanta in `ReadSet::record_scan`, and per-page
   buffer reallocations in `visit_admitted`.

## Engine changes

All changes execute through the real SQL entry points (`SqlDatabase::execute`),
preserve exact query outputs, schema/type/UTF-8/JSON corruption checks, snapshot
isolation, read-set/visit/memory resource bounds, on-disk formats, and crash
durability:

- **Hardware short-slice CRC-32 and buffer reuse (`src/log.rs`)**: added
  `crc32_ieee` using unaligned `aarch64` hardware `__crc32d`/`__crc32w`/`__crc32h`/`__crc32b`
  instructions for slices `< 1536` bytes (falling back to `crc32fast::hash` for
  larger slices and non-`aarch64` targets), and added `LogReadAhead::with_buf`
  / `into_buf` to reuse scan buffers without re-zeroing.
- **Table-aligned direct-slot flat decoder (`src/document/flat.rs`, `src/document/transaction.rs`, `src/store/transaction.rs`, `src/checkpoint_store/transaction.rs`)**:
  added `FlatRowLayout` with inline masked `u64` `FieldPrefix` matching, ASCII
  fast-path UTF-8 validation, typed scalar parsing/skipping with full JSON +
  schema validation (unneeded columns still validate grammar and type while
  skipping slot writes; unusual/float/escaped/extra-field rows decline to the
  full decoder), once-per-scan metadata/layout/buffer reuse, end-of-page
  `last_key_out` copying, and batched per-page accounting when unbounded.
- **Seeded open-addressed integer maps and fast SQL execution (`src/sql/int_map.rs`, `src/sql/exec.rs`, `src/sql/join.rs`, `src/sql/join_aggregate.rs`)**:
  introduced per-instance `RandomState`-seeded `IntMap<V>`, `IntGroupIndex`,
  and `HashGroupIndex` (eliminating double SipHash and heap bucket chasing),
  compiled `FlatFilter` conjunctions directly against `FlatRowLayout` slots,
  added `AggAcc::update_count_star` and `AggAcc::update_i64_fast`, elided
  proven-redundant exact same-type non-`Real` equality conjuncts from `step.on`
  when enforced by `Access::Point` / `Access::Hash`, and added a single-pass
  cached integer `Access::Point` path in `Executor::extend_batch`.
- **Checkpoint cursor and read-set allocation (`src/checkpoint_view.rs`, `src/checkpoint_store/read_set.rs`)**:
  streamlined `BlockCursor::next`, skipped per-key `key >= before` checks for
  blocks whose next verified block's first-key prefix is strictly `< before`,
  and scaled `ReadSet::record_scan` reservation quanta from 4 KiB up to 64 KiB
  with exact-deficit fallback near tight limits.
- **Automated suite runner (`scripts/benchmarks/sql_analytical.py`)**:
  extended with `--include-reverse-join` and `--suite` to run rotated
  multi-round comparisons of baseline EMDA, candidate EMDA, SQLite, PostgreSQL,
  and pgrust with `os.wait4` CPU / peak RSS tracking, binary SHA-256 hashes,
  independent result validation, and explicit `unavailable` records when an
  external engine is not installed.

## Versions and settings

- **Baseline commit**: `55fe150574e291479d9ebe609d54ca725daa4505`
- **Toolchains**: `rustc 1.100.0 (0ef1bc386 2026-11-09)` (stable), verified
  `fmt` and warnings-denied `clippy --all-targets` on both stable and
  `rustc 1.85.0 (4d91de4e4 2025-02-17)`.
- **Workload**: 50,000 `events` rows + 64 `kinds` rows, 5 verified queries
  (`scan`, `filter`, `group`, `join_group`, `reverse_join_group`), 3 rotated
  rounds x 30 samples = 90 pooled samples per cell.
- **SQLite**: bundled `3.49.1` (`libsqlite3-sys 0.33.0`, `rusqlite 0.35.0`),
  WAL, `synchronous=FULL`, 8 MiB cache target, `temp_store=DEFAULT`, no
  secondary indexes beyond primary keys.
- **PostgreSQL (macOS warm)**: `PostgreSQL 19.0 (Homebrew)` over private Unix
  socket (`pgbench` prepared mode), `fsync=on`, `synchronous_commit=on`,
  `full_page_writes=on`, `wal_sync_method=fsync_writethrough`,
  `default_transaction_isolation=serializable`, `jit=off`.
- **PostgreSQL (Raspberry Pi 5 cold/warm)**: `postgres:19.0-bookworm`
  (`sha256:f8b826440669ad283328d2ac8326682539eddd91867904ad5abf4ec19269d241`),
  CPUs `0-1`, `fsync=on`, `synchronous_commit=on`, `full_page_writes=on`,
  `wal_sync_method=fdatasync`, `default_transaction_isolation=serializable`,
  `jit=off`, `shared_buffers=64MB`, `io_method=sync`,
  `max_parallel_workers_per_gather=0`.
- **pgrust**: explicitly recorded as `unavailable` in both suite manifests
  (`pgrust` binary is not installed in either host environment; prior warm
  macOS reference figures on the 4-query subset remain in
  [2026-11-29-pgrust-analytical](../2026-11-29-pgrust-analytical/README.md)).

## Matched macOS warm results

Host: Apple M6, 16 GiB RAM, macOS 27.0 (`Darwin 27.0.0 arm64`), APFS.
Binaries: baseline SHA-256 `cd89d60735505a997e86d7eaea1f653b3af7cc63411a2bec36347b5e4572f56a`,
candidate SHA-256 `a734c428ca6335cd05b9be7950ac6452e7ebcf02231f6b279396db82462ade06`.

| Process (both EMDA stores, 5 queries x 30 samples) | Baseline CPU | Candidate CPU | Baseline peak RSS | Candidate peak RSS |
| --- | ---: | ---: | ---: | ---: |
| macOS, EMDA (median of 3 rounds) | 2.241 s | **1.199 s (-46.5%)** | 32.77 MiB | 32.80 MiB (+0.1%) |
| macOS, SQLite 3.49.1 (1 backend) | — | 0.412 s | — | 5.77 MiB |

| Store | Query | Baseline p50 / p95 (ms) | Candidate p50 / p95 (ms) | SQLite 3.49.1 p50 / p95 (ms) | PostgreSQL 19.0 p50 / p95 (ms) | EMDA vs base | EMDA vs SQLite |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ordinary | scan | 4.103 / 9.270 | 2.099 / 3.747 | 1.195 / 1.210 | 1.190 / 1.230 | -48.8% | +75.6% |
| ordinary | filter | 4.317 / 4.432 | 1.620 / 1.884 | 0.724 / 0.731 | 0.875 / 0.893 | -62.5% | +123.8% |
| ordinary | group | 5.110 / 5.290 | **1.906 / 1.947** | 3.291 / 3.317 | 2.302 / 2.350 | -62.7% | **-42.1% (win)** |
| ordinary | join_group | 6.608 / 6.718 | **2.625 / 2.660** | 3.833 / 3.854 | 2.419 / 2.551 | -60.3% | **-31.5% (win)** |
| ordinary | reverse_join_group | 5.622 / 5.740 | **2.411 / 2.462** | 3.835 / 3.867 | 2.409 / 2.547 | -57.1% | **-37.1% (win)** |
| checkpoint | scan | 5.296 / 5.449 | 2.485 / 2.515 | 1.195 / 1.210 | 1.190 / 1.230 | -53.1% | +107.9% |
| checkpoint | filter | 5.574 / 5.706 | 2.402 / 2.420 | 0.724 / 0.731 | 0.875 / 0.893 | -56.9% | +231.8% |
| checkpoint | group | 6.372 / 6.566 | **2.655 / 2.769** | 3.291 / 3.317 | 2.302 / 2.350 | -58.3% | **-19.3% (win)** |
| checkpoint | join_group | 8.146 / 8.259 | **3.404 / 3.442** | 3.833 / 3.854 | 2.419 / 2.551 | -58.2% | **-11.2% (win)** |
| checkpoint | reverse_join_group | 7.218 / 7.355 | **3.142 / 3.195** | 3.835 / 3.867 | 2.409 / 2.547 | -56.5% | **-18.1% (win)** |

On macOS warm runs, EMDA now beats SQLite 3.49.1 on all 6 grouped and joined
analytical cells across both `ordinary` and `checkpoint` stores, beats
PostgreSQL 19.0 on `ordinary group` (-17.2%), and matches PostgreSQL 19.0 on
`ordinary reverse_join_group` (2.411 vs 2.409 ms).

## Matched Raspberry Pi 5 cold and warm NVMe results

Host: Raspberry Pi 5, `Linux 6.12.47+rpt-rpi-2712 aarch64`, NVMe ext4, pinned to
CPUs `0-1`, disposable fixture cleaned after run. Built inside `rust:1-bookworm`
(`baseline` SHA-256 `c702abb49871496b4bbedadf085b18f7bb94a6e0f0882490b1ee3ceeb148a173`,
`candidate` SHA-256 `dfd3141ac69d2f51a9c3bc71067200c4586e88cffb6c51b783f4c750fdb831f8`;
only non-semantic formatting and Clippy lint cleanup — collapsed `if`,
`BuildHasher::hash_one`, and lifetime elision — followed on the macOS final run).

Every cold query verified real NVMe storage reads and every paired warm query
issued 0 storage read bytes:
- **EMDA (both stores, baseline & candidate)**: `5,352.0 KiB` (`5,480,448 B`) cold / `0 B` warm
- **SQLite 3.49.1**: `676.0 KiB` (`692,224 B`) cold / `0 B` warm (7.92x fewer bytes than EMDA)
- **PostgreSQL 19.0**: `2,168.0–2,176.0 KiB` (`2,220,032–2,228,224 B`) cold / `0 B` warm (2.46x fewer bytes than EMDA)

| Process (cold+warm suite, CPUs 0-1) | Baseline CPU | Candidate CPU | Baseline peak RSS | Candidate peak RSS |
| --- | ---: | ---: | ---: | ---: |
| Pi 5, EMDA (both stores, median of 3 rounds) | 17.051 s | **9.374 s (-45.0%)** | 19.94 MiB | 20.59 MiB (+3.3%) |
| Pi 5, SQLite 3.49.1 (1 backend) | — | 3.551 s | — | 16.28 MiB |

| Store | Cache | Query | Baseline p50 / p95 (ms) | Candidate p50 / p95 (ms) | SQLite 3.49.1 p50 / p95 (ms) | PostgreSQL 19.0 p50 / p95 (ms) | EMDA vs base | EMDA vs SQLite |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ordinary | cold | scan | 19.724 / 20.448 | 12.989 / 13.309 | 6.316 / 6.442 | 7.422 / 7.612 | -34.1% | +105.7% |
| ordinary | cold | filter | 20.990 / 21.716 | 12.900 / 12.952 | 3.607 / 3.626 | 6.207 / 6.277 | -38.5% | +257.6% |
| ordinary | cold | group | 23.694 / 23.944 | **13.334 / 13.404** | 15.170 / 15.713 | 11.387 / 13.329 | -43.7% | **-12.1% (win)** |
| ordinary | cold | join_group | 32.163 / 32.487 | **16.430 / 16.629** | 17.312 / 17.409 | 11.746 / 11.920 | -48.9% | **-5.1% (win)** |
| ordinary | cold | reverse_join_group | 28.626 / 29.620 | 17.900 / 18.161 | 17.279 / 17.431 | — | -37.5% | +3.6% |
| ordinary | warm | scan | 18.675 / 19.207 | 9.528 / 9.860 | 5.740 / 5.822 | 5.415 / 5.511 | -49.0% | +66.0% |
| ordinary | warm | filter | 19.923 / 20.360 | 9.127 / 9.344 | 2.949 / 2.962 | 3.875 / 3.910 | -54.2% | +209.5% |
| ordinary | warm | group | 22.514 / 22.801 | **10.448 / 10.562** | 14.495 / 14.960 | 9.614 / 9.843 | -53.6% | **-27.9% (win)** |
| ordinary | warm | join_group | 31.232 / 31.626 | **14.972 / 15.173** | 16.522 / 16.611 | 9.910 / 9.994 | -52.1% | **-9.4% (win)** |
| ordinary | warm | reverse_join_group | 27.563 / 28.197 | **15.180 / 15.709** | 16.509 / 16.677 | — | -44.9% | **-8.1% (win)** |
| checkpoint | cold | scan | 25.051 / 25.281 | 17.118 / 17.536 | 6.316 / 6.442 | 7.422 / 7.612 | -31.7% | +171.0% |
| checkpoint | cold | filter | 26.489 / 26.629 | 16.754 / 17.274 | 3.607 / 3.626 | 6.207 / 6.277 | -36.8% | +364.5% |
| checkpoint | cold | group | 28.920 / 30.056 | 17.379 / 17.841 | 15.170 / 15.713 | 11.387 / 13.329 | -39.9% | +14.6% |
| checkpoint | cold | join_group | 37.648 / 38.003 | 20.469 / 21.726 | 17.312 / 17.409 | 11.746 / 11.920 | -45.6% | +18.2% |
| checkpoint | cold | reverse_join_group | 34.286 / 35.645 | 21.947 / 23.157 | 17.279 / 17.431 | — | -36.0% | +27.0% |
| checkpoint | warm | scan | 24.020 / 24.290 | 14.670 / 15.249 | 5.740 / 5.822 | 5.415 / 5.511 | -38.9% | +155.6% |
| checkpoint | warm | filter | 25.363 / 25.600 | 13.897 / 14.559 | 2.949 / 2.962 | 3.875 / 3.910 | -45.2% | +371.2% |
| checkpoint | warm | group | 27.831 / 28.504 | 15.268 / 15.850 | 14.495 / 14.960 | 9.614 / 9.843 | -45.1% | +5.3% |
| checkpoint | warm | join_group | 36.788 / 37.095 | 19.245 / 20.157 | 16.522 / 16.611 | 9.910 / 9.994 | -47.7% | +16.5% |
| checkpoint | warm | reverse_join_group | 33.247 / 34.212 | 19.739 / 20.750 | 16.509 / 16.677 | — | -40.6% | +19.6% |

On Raspberry Pi 5, EMDA ordinary beats SQLite 3.49.1 on both **cold NVMe**
(`group` -12.1%, `join_group` -5.1%) and **warm** (`group` -27.9%, `join_group`
-9.4%, `reverse_join_group` -8.1%) even while reading 7.92x more physical bytes
from NVMe on cold queries.

## Regression controls (macOS)

- **Single-row lookup (`examples/sql_pk_read_bench.rs`, 4,096 rows, p50 / p95 us)**:
  - `ordinary flat`: `3.583 / 3.792 -> 3.417 / 3.584 us` (-4.6%)
  - `ordinary escaped`: `2.375 / 2.667 -> 2.333 / 2.625 us` (-1.8%)
  - `checkpoint flat`: `1.833 / 1.917 -> 1.875 / 1.958 us` (+2.3%)
  - `checkpoint escaped`: `1.791 / 1.833 -> 1.792 / 1.834 us` (+0.1%)
- **Single/batch/small-table SQL (`examples/sql_bench.rs`, 2,000 rows, 100 ops, median of 3 alternating rounds, p50 us)**:
  - `emda-store`: `pk_select 18.9 -> 19.2` (+1.6%), `insert 3935.6 -> 3956.3` (+0.5%), `full_select 1108.6 -> 1107.2` (-0.1%), `tx_10_updates 3978.6 -> 3975.5` (-0.1%), `idx_eq 23.2 -> 23.2` (0.0%), `sum_where 649.7 -> 655.6` (+0.9%), `group_by_100 805.1 -> 804.8` (-0.0%), `count_star 17.6 -> 19.4` (+1.8 us).
  - `emda-checkpoint`: `pk_select 18.9 -> 19.1` (+1.1%), `insert 3959.0 -> 3954.1` (-0.1%), `full_select 1139.9 -> 1205.0` (+5.7%), `tx_10_updates 3953.2 -> 3977.1` (+0.6%), `idx_eq 24.3 -> 24.3` (0.0%), `count_star 75.5 -> 75.7` (+0.3%), `sum_where 711.5 -> 713.0` (+0.2%), `group_by_100 859.5 -> 857.4` (-0.2%).
- **Concurrent contention (`examples/document_contention_bench.rs`, 3 clients, 150 cycles, 500 docs, 9 reads/cycle, reopen verified)**:
  - `ordinary`: `4,093.6 -> 6,381.5 ops/s` (+55.9%), lookup p50 `20.58 -> 20.33 us` (-1.2%)
  - `checkpoint`: `4,228.6 -> 4,322.7 ops/s` (+2.2%), lookup p50 `19.54 -> 19.62 us` (+0.4%)

## Retained cross-engine coverage by data model

Existing benchmark harnesses in `scripts/benchmarks/` remain intact and keep
engines compared only on matching data models and durability:
- **SQL (relational)**: `sql_analytical.py` (EMDA, SQLite, PostgreSQL, pgrust),
  `sql_analytical_postgres_cold.py`, `sql_postgres.py`, and `durable_sql_write.py`
  (PostgreSQL). MySQL still needs a matched fixture and measured results.
- **Document / KV**: `document_contention.py` / `services.py` (MongoDB,
  PostgreSQL), `durable_kv_write.py` / `embedded.py` (Redis, LMDB, SQLite).

## Remaining gaps and next engineering targets

1. **Cold & warm `scan` and `filter` vs SQLite (and PostgreSQL 19.0)**:
   - *Measured gap*: macOS warm `ordinary filter` is `1.620 ms` vs SQLite `0.724 ms` (2.24x) and `ordinary scan` is `2.099 ms` vs SQLite `1.195 ms` (1.76x); Pi 5 cold `ordinary filter` is `12.900 ms` vs SQLite `3.607 ms` (3.58x).
   - *Cause*: EMDA stores each row as self-describing JSON text inside a per-record framed log (`~110 B/row` -> `5,352 KiB` cold NVMe reads vs SQLite's binary B-tree `676 KiB` = 7.92x more bytes and PG19's `2,168 KiB` = 2.46x more bytes), requiring per-record CRC-32 + JSON field-name matching + ASCII decimal parsing + key encoding verification on every row.
   - *Next target*: compact schema-versioned binary row encoding (or columnar page/block representation for SQL tables) with block-level checksums so cold storage reads shrink from ~5.35 MiB toward <1 MiB and row decode becomes fixed-offset integer loads instead of ASCII JSON parsing.
2. **Checkpoint backend vs ordinary backend (+0.4–0.8 ms on macOS, +3.5–5.1 ms on Pi 5)**:
   - *Measured gap*: Pi 5 warm `checkpoint filter` is `13.897 ms` vs `ordinary filter` `9.127 ms` (+4.77 ms); macOS warm `checkpoint filter` is `2.402 ms` vs `ordinary filter` `1.620 ms` (+0.78 ms).
   - *Cause*: `CheckpointStore` still records all 50,000 scanned keys in `ReadSet::record_scan` (for SSI read-set tracking) and verifies per-entry checkpoint block framing on every read.
   - *Next target*: evaluate range-predicate read-set tracking (recording `[after, before)` range witnesses instead of 50,000 individual keys for read-only analytical scans while preserving strict serializable conflict detection) and a compact binary block layout inside `CheckpointView`.
3. **`REAL`-heavy workloads**: The direct-slot reader uses the existing numeric
   parser, including its exact-float path. The small-table controls do not
   isolate floating-point decoding. A dedicated fixture is still needed.
4. **Vectorized / columnar gap vs `pgrust` columnar (`0.023–0.213 ms` warm in prior report)**:
   - *Cause*: row-at-a-time JSON execution cannot match SIMD columnar scanning over compressed 4-byte integer columns.
   - *Next target*: after compact binary storage, add batch-at-a-time vectorized column filters and aggregates over contiguous typed column slices.

## Reproduction

```sh
# 1. Build baseline and candidate binaries
cargo build --locked --release --example sql_analytical_bench

# 2. Run rotated 3-round macOS suite (EMDA baseline, candidate, SQLite, PostgreSQL 19; pgrust recorded unavailable if absent)
python3 -m scripts.benchmarks.sql_analytical /tmp/workload5.json \
  --suite --include-reverse-join \
  --baseline-bin /path/to/base_bench \
  --candidate-bin target/release/examples/sql_analytical_bench \
  --pg-bin /opt/homebrew/opt/postgresql@19/bin \
  --rounds 3 --work /tmp/emda-suite > mac_suite_final.json

# 3. On Linux (e.g. Raspberry Pi 5 NVMe), add --compare-log-cache --cpus 0-1
python3 -m scripts.benchmarks.sql_analytical /tmp/workload5.json \
  --suite --include-reverse-join --compare-log-cache --cpus 0-1 \
  --baseline-bin /path/to/base_bench \
  --candidate-bin /path/to/cand_bench \
  --rounds 3 --work /tmp/emda-pi-suite > pi_suite_results.json

# 4. Summarize the raw archive
tar -xzf benchmarks/results/2026-11-29-sql-analytical-direct-slots/raw-results.tar.gz -C /tmp/emda-raw
python3 /tmp/emda-raw/summarize.py /tmp/emda-raw
```

The [raw evidence archive](raw-results.tar.gz) contains `mac_suite_final.json`,
`pi_suite_results.json`, `pi_pg_cold.json`, all macOS regression controls
(`sql_pk_read_bench`, 3-round `sql_bench`, `document_contention_bench`), and
`summarize.py`.

## Verification of the integrated revision

The independent rerun used `3e9df7d4`. Review removed a speculative
checkpoint read-set allocation that could run ahead of the reservation and
restored full intermediate join-batch admission before output. The harness
now captures both subprocess streams without pipe backpressure and rejects
missing result rows, wrong sample counts and invalid cache evidence.

The baseline binaries come from the arena verification of `0553440c`.
The subsequent changes before `55fe1505` add evidence and equivalent
parentheses to the integer key encoder. Each host rotated the two EMDA
binaries and SQLite 3.49.1 over three rounds at 50,000 events and 64 lookup
rows. On macOS, the suite also ran PostgreSQL 19.0 with its own fresh cluster
for each round. Its measurements used the `pgbench` client over loopback.

On macOS, process CPU across both EMDA stores fell from 2.217 to 1.048 s
and peak RSS from 32.50 to 32.20 MiB. All six grouped and joined macOS
medians beat SQLite. PostgreSQL led both join medians, and EMDA led
PostgreSQL on ordinary-store grouping.

| Warm query on macOS | EMDA ordinary p50 (ms) | SQLite p50 (ms) | PostgreSQL p50 (ms) |
| --- | ---: | ---: | ---: |
| Scan | 1.966 | 1.208 | 1.227 |
| Filter | 1.665 | 0.733 | 0.895 |
| Group | 1.977 | 3.316 | 2.326 |
| Join and group | 2.707 | 3.882 | 2.428 |
| Join and group, reversed inputs | 2.495 | 3.879 | 2.435 |

On Raspberry Pi 5, CPU across both EMDA stores fell from 17.305 to
9.634 s and peak RSS moved from 20.58 to 20.72 MiB. On ordinary storage
EMDA beat SQLite on grouping and forward join in both cache conditions,
and on the warm reverse join. The final cold filter still took 12.932 ms
versus 3.621 ms on SQLite. The cold/warm counters verified actual storage
reads for each cold sample and zero storage reads for every warm control.

| Host | Store | Cache | Query | Baseline p50 / p95 (ms) | Candidate p50 / p95 (ms) | SQLite p50 / p95 (ms) | EMDA p50 change |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| mac | ordinary | warm | scan | 4.636 / 7.273 | 1.966 / 3.189 | 1.208 / 1.570 | -57.6% |
| mac | ordinary | warm | filter | 4.598 / 7.081 | 1.665 / 2.203 | 0.733 / 0.896 | -63.8% |
| mac | ordinary | warm | group | 5.193 / 7.042 | 1.977 / 2.407 | 3.316 / 4.316 | -61.9% |
| mac | ordinary | warm | join_group | 6.671 / 9.177 | 2.707 / 3.562 | 3.882 / 4.566 | -59.4% |
| mac | ordinary | warm | reverse_join_group | 5.747 / 7.951 | 2.495 / 3.217 | 3.879 / 5.009 | -56.6% |
| mac | checkpoint | warm | scan | 5.403 / 6.816 | 2.573 / 3.179 | 1.208 / 1.570 | -52.4% |
| mac | checkpoint | warm | filter | 5.626 / 7.147 | 2.472 / 3.020 | 0.733 / 0.896 | -56.1% |
| mac | checkpoint | warm | group | 6.445 / 8.421 | 2.753 / 3.580 | 3.316 / 4.316 | -57.3% |
| mac | checkpoint | warm | join_group | 8.372 / 11.054 | 3.507 / 4.362 | 3.882 / 4.566 | -58.1% |
| mac | checkpoint | warm | reverse_join_group | 7.435 / 9.815 | 3.241 / 4.304 | 3.879 / 5.009 | -56.4% |
| pi | ordinary | cold | scan | 19.879 / 21.872 | 13.033 / 13.131 | 6.485 / 6.756 | -34.4% |
| pi | ordinary | cold | filter | 21.316 / 23.746 | 12.932 / 13.448 | 3.621 / 3.675 | -39.3% |
| pi | ordinary | cold | group | 23.721 / 24.501 | 13.347 / 15.116 | 15.232 / 15.686 | -43.7% |
| pi | ordinary | cold | join_group | 32.858 / 36.948 | 15.855 / 16.043 | 17.371 / 18.037 | -51.7% |
| pi | ordinary | cold | reverse_join_group | 29.360 / 33.016 | 17.992 / 18.683 | 17.561 / 18.679 | -38.7% |
| pi | ordinary | warm | scan | 18.759 / 20.289 | 9.598 / 9.749 | 5.836 / 6.150 | -48.8% |
| pi | ordinary | warm | filter | 20.159 / 22.006 | 9.268 / 10.455 | 2.952 / 3.022 | -54.0% |
| pi | ordinary | warm | group | 22.558 / 23.308 | 10.423 / 12.206 | 14.534 / 14.996 | -53.8% |
| pi | ordinary | warm | join_group | 31.721 / 35.349 | 14.194 / 14.520 | 16.552 / 17.260 | -55.3% |
| pi | ordinary | warm | reverse_join_group | 28.359 / 30.806 | 15.196 / 16.216 | 16.841 / 17.908 | -46.4% |
| pi | checkpoint | cold | scan | 25.176 / 27.259 | 17.762 / 19.785 | 6.485 / 6.756 | -29.4% |
| pi | checkpoint | cold | filter | 26.817 / 30.263 | 17.345 / 17.936 | 3.621 / 3.675 | -35.3% |
| pi | checkpoint | cold | group | 28.992 / 32.712 | 17.992 / 20.290 | 15.232 / 15.686 | -37.9% |
| pi | checkpoint | cold | join_group | 37.920 / 42.788 | 20.579 / 20.854 | 17.371 / 18.037 | -45.7% |
| pi | checkpoint | cold | reverse_join_group | 35.009 / 38.551 | 22.683 / 25.481 | 17.561 / 18.679 | -35.2% |
| pi | checkpoint | warm | scan | 24.086 / 26.180 | 15.281 / 17.081 | 5.836 / 6.150 | -36.6% |
| pi | checkpoint | warm | filter | 25.791 / 28.113 | 14.465 / 15.085 | 2.952 / 3.022 | -43.9% |
| pi | checkpoint | warm | group | 28.015 / 31.195 | 15.851 / 18.007 | 14.534 / 14.996 | -43.4% |
| pi | checkpoint | warm | join_group | 36.897 / 39.502 | 19.250 / 19.535 | 16.552 / 17.260 | -47.8% |
| pi | checkpoint | warm | reverse_join_group | 34.027 / 36.885 | 20.303 / 22.970 | 16.841 / 17.908 | -40.3% |

The final pass ran 54 targeted Rust tests. Stable and Rust 1.85 Clippy
passed on all targets. Python 3.15 ran 214 tests with one Linux-only skip,
including coverage for verbose subprocess output and invalid cache
evidence.

The [verification archive](verification.tar.gz) contains the final suites,
build and test logs, and review patch. Run `python3 verify-final.py .` from
the extracted archive to regenerate the table and CPU/RSS totals. The
PostgreSQL trials and unavailable pgrust statuses are included in the
suite JSON. This rerun did not measure MySQL, MongoDB, Redis or LMDB.

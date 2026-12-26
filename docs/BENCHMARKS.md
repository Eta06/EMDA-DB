# Benchmark plan

A local comparison harness covers ten engines and six byte-key workloads; no general competitive performance claim has been established. The goal is to improve latency, throughput, scalability, and resource efficiency. **No performance optimization is accepted if it violates the durability, isolation, or recovery guarantees in force.** See the [storage and transaction contract](STORAGE_TRANSACTION_CONTRACT.md). No database can be assumed fastest at every operation or workload.

## Embedded atomic writes and economy group commit

Compare [embedded group encoding](../benchmarks/results/2026-12-13-group-split/)
with [mixed TLS under 64 MiB](../benchmarks/results/2026-12-13-group-tls/).
The server run reversed the initial choice to encode directly into the
group buffer. Large-value process memory rose in every pair and small-value
tail latency exceeded the regression limit.

The [Linux insert comparison](../benchmarks/results/2026-12-13-atomic-writes/)
keeps the total key count constant across single writes and atomic batches.
For example, after building the release example, compare four writers
in a disposable disk-backed TMPDIR:

```sh
bench=target/release/examples/durable_kv_write_bench
"$bench" economy 4 512 1 --scale
"$bench" economy-point 4 512 1 --scale
"$bench" economy 4 64 8 --scale
```

The arguments after the engine are writers, requests per writer and keys
per request. `economy` uses the embedded put and write_batch APIs.
`economy-point` measures the experimental deadline-aware single-write
path used by the server, without TLS. It reports group syncs and fallback
single commits. Use batches only when the application can commit all
keys together. Compare latency per commit and throughput per key separately.

## Durable KV against version-pinned competitors

On Linux, build `durable_kv_write_bench` against the SQLite version named
in the run. A private build can use the published SQLite amalgamation in a
vendored copy of `libsqlite3-sys`. Use a binding that exposes the selected
LMDB series. The matrix checks each engine's reported version at runtime
and records the binary digests and the Redis image. For example:

```sh
python3 -m scripts.benchmarks.kv_matrix \
  --binary target/release/examples/durable_kv_write_bench \
  --directory "$FIXTURES" --output "$RESULTS/kv.json" \
  --revision "$(git rev-parse HEAD)" --clients 1 3 16 --rounds 3 \
  --client-cpus 0-1 --server-cpus 2-3 \
  --workloads mixed single batch writes \
  --redis-image 'redis@sha256:56a1737794e36c3ebe8a4544a8ab421af3ab1a6488fb2238aec228c404933fed' \
  --redis-version 8.12.0 --sqlite-version 3.54.1 --lmdb-version 1.0.2
```

`--candidate` and `--candidate-revision` add a second EMDA build to
the rotated cases. With a Linux candidate that supports it,
`--candidate-preallocated` selects `Store::open_preallocated` with a
2 MiB creation reserve and an 8 MiB log ceiling.
`--baseline-preallocated` selects that same mode for the baseline
executable. Initialization and
reopen are outside the timed window and included in process resource
measurements. SQLite uses WAL with `synchronous=FULL`. LMDB uses
synchronous data and metadata commits, and Redis uses AOF with
`appendfsync=always`. Redis runs over loopback on separate CPUs. The
matrix records its client process and server resources separately.
Each run uses a disposable store and checks every acknowledged key and
value after reopening. The output includes raw samples, pooled p50,
p95, p99, p99.9 and p99.99, and median whole-window time and entry
throughput. When every EMDA round has a matching SQLite, LMDB, and
Redis case, `paired_competitor_comparison` reports separate wins
for the write median and total completion time. An aggregate win
requires a strictly lower measurement than each competitor in that
round. The per-competitor results include write p50, write p99 and
completion wins, with signed median paired deltas. Negative deltas
favor EMDA. Each opponent records its transport.

For scaling, add `--scale-requests-per-client N` to set the request
count for mixed writes, writes without reads, and atomic batch work.
A batch request still contains 1,000 keys. The single-request control
keeps one request. Use `--case-timeout SECONDS` for larger cases.
Use `--sqlite-busy-timeout SECONDS` when a large concurrent fixture
needs more than SQLite's default 15-second lock wait. The wait is part
of the timed request and the driver checks the reported setting.
`--sqlite-binary` and `--sqlite-revision` can pin that executable
separately while retaining the exact EMDA binaries.
Scaled requests generate one request of keys at a time and retain
latency samples. After restart Redis verifies values in chunks and LMDB
sizes its map from the fixture count. A scaled preallocated Store keeps
its 2 MiB creation reserve and uses a larger ceiling sized from the
fixture. File growth during the workload is part of the timed window.
The maximum fixture size is 20 million keys per case.

After a controlled failure, pass the partial report to `--resume-from`
and choose a fresh `--output` path. The driver revalidates the
completed prefix against the binary fingerprints, benchmark settings,
case order and exact reopen counts before running the remaining cases.
You can raise `--case-timeout` for the retry. Keep the SQLite lock wait
and other measured settings consistent.

## Competitor benchmark records

Keep every competitor speed-test attempt, including warmups when the
driver records them, measurement samples, smoke runs, errors,
interruptions, and runs later ruled invalid. Give each workload a stable
name and each attempt a new directory. Keep historical results under
[`benchmarks/results`](../benchmarks/results). A retry gets a new attempt
directory and can reference the earlier attempt in its report.

Use the recorder around the existing benchmark driver. Give the driver
its own sample file or phase subdirectory inside the attempt directory.
For example, after building the release example:

```sh
case_dir=benchmarks/results/2026-11-24-retained-compare-attempt-01
python3 -m scripts.benchmarks.record_case \
  --directory "$case_dir" --case retained-recovery-sqlite -- \
  python3 examples/authorized_recovery_bench.py \
    target/release/examples/authorized_recovery_bench "$case_dir/phases" \
    1048576 6 --sqlite --wide-suffix
```

The recorder saves the command, source revision, tracked-change status,
platform, times and exit outcome in `attempt.json` and the original
combined output in `command.log`. Abrupt termination of the recorder can
leave the initial `running` record and partial output. Preserve both and
label the attempt interrupted when reporting it. Supply credentials via
the driver's documented environment handling, since arguments are recorded.
Review output for secrets before archiving or uploading.

Preserve the driver's per-case raw results and verification status along
with the recorder files. Include engine versions and settings, durability
mode, fixture and seed, workload size, concurrency, repetitions and order,
filesystem, cache conditions and binary hashes. Include a source diff for
an uncommitted comparison. Record why any sample is ineligible for a
summary, keeping the original values and logs. A summary table cannot
replace the raw results. Retain measured CI artifacts in the repository
before the provider's artifact retention period expires.
The CI and release smoke workflows upload the attempt records and
generated sample reports even when a benchmark command fails.
An active `main` CI run can finish uploading its results after a newer
push. GitHub keeps the newest pending run in that branch's queue and
supersedes stale pull request runs. See the
[workflow concurrency rules](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).

Existing comparisons are linked throughout this page. Start with the
[ten-engine matrix](LOCAL_COMPARISON_2026_11_03.md), the
[million-key recovery and restore comparison](../benchmarks/results/2026-11-23-million-key-authorized-restore/README.md),
the [larger-suffix recovery comparison](../benchmarks/results/2026-11-24-million-key-wide-suffix/README.md),
and the [compound range comparison](COMPOUND_RANGE_CURRENT_2026_11_05.md).
The [hosted cross-engine archive](../benchmarks/results/2026-11-24-hosted-competitor-cases/README.md)
preserves the raw artifacts from 206 workflow runs, indexed by commit and
run ID.

The [cold wake admission benchmark](../benchmarks/results/2026-11-29-cold-wake-admission/README.md)
measures successful requests, overload responses and latency under a burst
of authenticated cold project reads.

The [SQL advisor evaluation](../benchmarks/results/2026-11-29-advisor-evaluation/README.md)
measures index read performance and write amplification on a Mac and a
Raspberry Pi and includes a local model's schema-only SQL suggestions.

## Step 6 priority benchmark: pgrust

- [x] Pin [pgrust](https://github.com/malisper/pgrust) and stock PostgreSQL
  for the [paired row-store benchmark](../benchmarks/results/2026-11-29-pgrust-row-store/README.md).
- [x] Measure the [borrowed SQL point projection](../benchmarks/results/2026-11-29-sql-point-projection/README.md)
  on warm prepared reads, with escaped rows as a fallback control.
- [x] Run a [matched warm analytical fixture](../benchmarks/results/2026-11-29-pgrust-analytical/README.md)
  on pgrust row and columnar storage, PostgreSQL and EMDA.
- [x] Verify [checkpoint range tracking](../benchmarks/results/2026-11-29-checkpoint-range-prefix/README.md)
  on all four 50,000-row analytical queries and publish the memory measurements.
- [ ] Reproduce a representative subset of the analytical comparison.
  The pgrust project reports a per-query maximum of 1,600× over published
  PostgreSQL results for cold ClickBench queries on AWS Graviton4 with
  its `pgrcolumnar` storage layout. Reproduce it before using that result to
  inform EMDA-DB engineering.

Use the same host, dataset, query semantics, concurrency and durability
settings for paired runs. Measure stock PostgreSQL and pgrust row storage
alongside EMDA-DB on indexed point reads, durable writes and mixed
transactions. Use a separate analytical comparison for pgrust's row and
columnar paths on shared scans, filters, joins and aggregates. Match cold
and warm cache conditions, verify query results and report latency,
throughput, CPU and peak memory with raw samples. Record CPU target and
whether JIT was used. Profile batching, operator fusion and SIMD on
applicable EMDA-DB workloads before selecting engine changes.

### Cross-engine workload and resource matrix

The [durable SQL write matrix](../benchmarks/results/2026-11-29-durable-sql-writes/README.md)
covers single-row commits, 1,000 separate commits and 1,000-row atomic
batches on EMDA, SQLite, PostgreSQL and pgrust with one and three clients.
It reports embedded CPU and peak RSS and separately tests the servers'
set-based batch path.

The [SQL storage comparison](../benchmarks/results/2026-11-29-durable-sql-storage/README.md)
adds file allocations, PostgreSQL and pgrust WAL counters, and Linux
process I/O and sync-call counts on the Raspberry Pi NVMe drive.

The [SQL service resource comparison](../benchmarks/results/2026-11-29-sql-service-resources/README.md)
separates client and server CPU, includes reaped workers, and records
idle memory snapshots for EMDA, PostgreSQL and pgrust on macOS.

The [TLS response comparison](../benchmarks/results/2026-11-29-tls-response-path/README.md)
tests bounded handler reuse and a smaller wire buffer change separately.
The frame path reduced allocation and writer calls on byte-identical
responses. End-to-end CPU results were mixed.

The [SQL read syntax cache](../benchmarks/results/2026-11-29-read-sql-cache/README.md)
isolates parser allocation savings and compares repeated and alternating
queries over hybrid TLS, with regular SQL writes as a control.

The [document contention comparison](../benchmarks/results/2026-11-29-document-contention/README.md)
runs 1,000 durable replacements and indexed reads per client against
MongoDB 9.0.8, PostgreSQL 19.0 and embedded controls on the Pi. It also
records the separate Mac allocation trial for document key reuse.

The [durable key-value matrix](../benchmarks/results/2026-11-29-durable-kv-matrix/README.md)
compares EMDA, SQLite, LMDB and Redis 8.12.0 on the Pi for singleton,
1,000-commit and 1,000-key atomic workloads. It includes reopen checks,
client and server CPU, and a separate single-record append trial.

The [pending-key allocation comparison](../benchmarks/results/2026-11-29-commit-pending-keys/README.md)
isolates an ordinary-store improvement of 1,000 fewer allocations and
49,000 fewer requested bytes in a 1,000-row atomic insert.

The [idle reaper comparison](../benchmarks/results/2026-11-29-idle-reaper/README.md)
measures context switches, CPU and peak RSS with 128 sleeping projects
and verifies TLS wake behavior separately.

Compare SQL operations with SQLite and PostgreSQL, document operations
with MongoDB, and key-value operations with relevant engines such as Redis
and LMDB. Include other supported competitors where the operation and
consistency guarantees can be paired. Record an unsupported case as an
explicit gap. Keep embedded, local server and network runs labeled.

For reads and writes, measure one operation, 1,000 independent operations,
and a 1,000-item atomic request where the engine supports it. Run one and
three clients with both independent keys and shared-key contention. Include
warm and cold recovery, selective and full scans, aggregation, compound
indexes, batch commit and mixed transactions. Record every configured
durability mode separately. Verify results, acknowledged writes on reopen,
errors, and retries before using a sample in a comparison.

Publish p50, p95, p99, operations per second, CPU time per completed
operation, peak memory and idle footprint. Attribute client and server
costs separately and record how memory is accounted for across worker
processes. Record log bytes and physical I/O where measurable. Use profiles
to pick the next change and rerun the same cases after each optimization.

## Concurrent writable recovery gate

The Linux CI gate starts four writer threads per mutation phase. Each
writer submits disjoint 128-operation batches. Ordinary and checkpoint
writers share the engine handle. Authorized retained writers share one
authority owner via a mutex. SQLite writers each use a WAL connection
with `synchronous=FULL`. Concurrent Linux mutation phases use one
allocator arena across all backends and request 256 KiB stacks per writer.

Each epoch reopens in fresh processes and verifies the complete ordered
key/value state. The 48 MiB address-space ceiling applies to checkpoint
and authorized retained mutation, reopen and verification phases. The
ordinary and SQLite controls run without that ceiling. See the
[CI command and assertions](../.github/workflows/ci.yml).

The retained phases open with a 432 MiB logical startup scan ceiling and
a 1,120 MiB logical per-mutation maintenance ceiling. The gate checks
both settings alongside the kernel address-space limits. Each phase
preserves its actual elapsed time and RSS in the raw results.

## macOS small-write comparison with SQLite

The [36 raw runs](../benchmarks/results/2026-11-23-macos-kv-sqlite.json)
compare EMDA V2 at revision `c13e03f` with bundled SQLite 3.49.1 on one
Apple M6, macOS 27.0, APFS, and Rust 1.85.0. The release `kv_bench` binary ran
each backend six times per workload, alternating backend order within
each pair. Fixtures began with 250 keys and 64-byte values. EMDA used
its normal witnessed acknowledgement path. SQLite used WAL and
`synchronous=FULL` with SQLite's default `fullfsync` setting. The
checks after the timer verified sampled contents after reopening.

| Workload | EMDA ops/s, median (range) | SQLite ops/s, median (range) | EMDA / SQLite write p99, median |
| --- | ---: | ---: | ---: |
| One client, 600 operations, 50% writes | 428 (423–439) | 58,636 (39,061–64,140) | 6.99 / 0.16 ms |
| Four clients, 400 operations each, 50% writes | 823 (802–849) | 28,370 (27,602–30,712) | 13.21 / 0.14 ms |
| Four clients, 300 writes each | 408 (388–435) | 21,074 (10,665–22,557) | 15.03 / 0.15 ms |

SQLite led in every run for throughput and write p99. The sync
implementations and durability guarantees differ. The run used one
development host without a quiet-window control, with correctness builds
running during part of the campaign. It measures small, warmed,
closed-loop workloads. CPU, memory, sync syscall timings and cold restart
are outside this run. The Linux V3 and multi-engine results below use
different fixtures and environments.

## Bounded managed suffix rebuild read volume

A paired Linux ARM64 test compared the verified prefix hash reuse with
baseline `7842a60`, using Rust 1.85.0 and fresh copies of the same tmpfs
fixture. The fixture had 256 acknowledged puts to one key with 64 KiB
values, a trusted checkpoint, and eight suffix puts with 16 KiB values.
Each run entered through `rebuild_managed_selection_bounded_with_limits`
with two keys per spill chunk, two-way merging and an eight-operation cap.

| Source reads during rebuild | Baseline | Prefix hash reuse |
| --- | ---: | ---: |
| `read` and `pread64` bytes returned for `records.log` | 67,659,780 | 50,744,880 |
| Successful source log read calls | 1,048 | 788 |

The byte difference of 16,914,900 equals one entire log read. The rebuilt
checkpoints were byte-identical, the source logs were unchanged, and both
managed reopens returned all nine expected values. Counts use the return
values from `strace -y -e trace=read,pread64` during rebuild only. They
measure application read volume on one fixture. Physical I/O, elapsed
time, and peak memory were outside this measurement.

## Verified checkpoint reopen comparison: 2026-11-04

The [raw paired results](../benchmarks/results/2026-11-04-checkpoint-open-comparison.json) compare full replay with `open_with_checkpoint` at source revision `01de13a`. Each fixture used 64-byte values and DB02 batches of up to 256 puts. Checkpoint creation and fixture preparation finished before a bounded quiet check; eight timed warm-cache opens per mode alternated order, and recovered sample values were verified after each timer. The benchmark process ran on CPUs 1–3 and orchestration on CPU 4 of the same four-CPU-quota Intel Xeon Platinum 8573C VM, with `/workspace` overlay storage. The backing storage and host interference are not controlled.

| Fixture | Full replay median (range) | Checkpoint median (range) | Checkpoint creation | Log / index bytes |
| --- | ---: | ---: | ---: | ---: |
| 100,000 writes, 1,000 keys | 19.684 ms (17.445–20.914) | 8.884 ms (8.012–26.597) | 37.413 ms | 9,310,194 / 26,100 |
| 25,000 writes, 10,000 keys | 5.857 ms (5.580–8.590) | 4.492 ms (4.322–5.105) | 17.241 ms | 2,327,576 / 260,100 |

The checkpoint had lower median reopen time in both fixtures, but its 26.597 ms run was slower than every full-replay run in the first fixture. Eight repetitions are exploratory, not an SLO or broad ranking. Creation blocks writes and its time is separate from reopen measurements. The checkpoint path still hashes every covered log byte, loads the complete live index into memory and requires a trusted separately stored digest. It does not provide bounded recovery time, bounded process memory, an independent backup, or physical power-loss evidence.

Both quiet checks passed. Whole-cgroup counters for the timed loops recorded no CPU throttling, memory-limit events or direct reclaim. The highest reported VM steal during either loop was 0.77%; these counters include the benchmark, are not per-engine attribution, and do not rule out host or storage interference. Commands, source and binary hashes, per-run values, and telemetry are in the raw file. Reproduce after building `checkpoint_bench` in release mode with `python3 scripts/checkpoint_compare.py --directory /path/to/disk --output results.json`; adjust CPU sets for the host.

## Expanded local comparison and Linux noise controls: 2026-11-03

The [complete report](LOCAL_COMPARISON_2026_11_03.md) records 264 runs across EMDA, SQLite (two binding/version configurations), PostgreSQL, Redis, MongoDB, Turso, RocksDB, LMDB, DuckDB and FoundationDB. It includes single/concurrent mixed workloads, read-only, write-only, 4 KiB values and CRUD cycles, plus 36 paired CPU-affinity measurements and eleven successful process-restart checks. The [methodology](COMPARISON_METHOD.md) documents durable settings, native versions, adapter overhead, VM controls and systems not measured.

In the four-client mixed test, EMDA measured 10,397 operations/s versus SQLite's 4,514; write p50/p99 were 628/1,323 µs versus SQLite's 288/13,816 µs. SQLite won write-only p50 and p99. The tables report medians and ranges of run-level quantiles; they do not establish broad feature parity or universal superiority.

Removing obsolete tmpfs build caches freed 7.6 GiB. The main matrix recorded no CPU throttling, direct memory reclaim or memory-limit events. Host steal remained, and pinning did not consistently help all engines in the calibration. No noisy runs were silently discarded; the interrupted pre-cleanup pass is retained separately. No engine code or durability setting changed for this comparison.

## V3 latency optimization: 2026-11-03

The [raw 192-run matrix](../benchmarks/results/2026-11-03-metadata-latency-comparison.json) compares V2 revision `9ceec73` with V3 revision `34f5bdb` and bundled SQLite 3.49.1. Each of eight workloads ran four times per engine through both direct Rust calls and the unchanged loopback adapter; engine order rotated between rounds. The matrix covers 1/4/8 clients, read-only/write-only/mixed operations, and 64-byte/4-KiB/128-KiB values. Each run uses a fresh store and deterministic workloads. Source hashes, binary hashes, exact commands, per-run values, and median/min/max summaries are recorded. The host reported an Intel Xeon Platinum 8573C with a four-CPU cgroup quota; data lived on `/workspace` overlay storage whose backing device was not independently established.

V3 replaces two sequential per-batch synchronization barriers with one **full inode `fsync`** covering both records and a checksummed xattr boundary. It retains sync-before-acknowledgement, record verification, failure poisoning, and detection of truncation below an intact witness. A separate immutable identity anchor detects missing or substituted headers. This requires Linux filesystem support for durable user xattrs; it does not establish hardware power-loss safety. Existing V2 stores keep the old protocol until explicitly copied with `Store::upgrade_format`. See the [storage contract](STORAGE_TRANSACTION_CONTRACT.md) for the changed internal ordering and filesystem assumptions.

Single client, direct Rust API, 2,000 operations over 250 cached keys, 64-byte values, roughly 50% writes. Entries are medians of four run-level measurements:

| Engine | Operations/s | Read p50 | Write p50 | Write p99 |
| --- | ---: | ---: | ---: | ---: |
| Before (V2) | 3,079 | 1.5 µs | 568.6 µs | 2,276.9 µs |
| After (V3) | 6,457 | 1.4 µs | 281.8 µs | 631.8 µs |
| SQLite WAL/FULL | 5,941 | 3.5 µs | 304.2 µs | 648.8 µs |

The new median write latency was 50.4% below V2 and 7.4% below SQLite in this workload. The SQLite p50 range was 204.6–319.7 µs versus V3's 257.0–285.0 µs: SQLite was faster in some individual runs. The ranges overlap, so this small sample does not establish a statistically reliable advantage over SQLite. V3 also had a 2.89 ms write-p99 outlier in one run; medians do not remove that observation.

Four clients, loopback adapter, 1,000 operations/client, 250 cached keys, 64-byte values, roughly 50% writes:

| Engine | Operations/s | Read p50 | Write p50 | Write p99 |
| --- | ---: | ---: | ---: | ---: |
| Before (V2) | 5,193 | 73.3 µs | 1,325.6 µs | 2,471.6 µs |
| After (V3) | 7,928 | 73.5 µs | 820.2 µs | 2,101.7 µs |
| SQLite WAL/FULL | 4,608 | 40.1 µs | 314.4 µs | 11,301.8 µs |

Here V3 reduced median write latency by 38.1% versus V2, but SQLite's median write was still much faster. V3 improved throughput and had lower aggregate write-p99 than SQLite; SQLite's p99 varied from 1.51 to 19.13 ms. In the four-client **direct-call** case, V3 write p50/p99 were 505.9/1,125.9 µs versus SQLite's 245.8/1,071.0 µs, while throughput was 13,814 versus 5,290 operations/s. The raw data also records p99.9, maximum latencies, and per-client completion times: SQLite's rare writer stalls can be hidden even by p99. Grouping, lock scheduling, and wire/client overhead affect these distributions differently. With one loopback client, V3's median write was 343.4 µs versus SQLite's 329.5 µs. There is no across-the-board SQLite latency win.

[Verification evidence](../benchmarks/results/2026-11-03-metadata-verification.json) records 90 Rust tests across stable/MSRV and release configurations, a 160,711-input local fuzz campaign, a process-kill test, and a cross-filesystem local restore drill. A separate syscall-count run with 100 initialization writes plus 1,000 measured writes counted V2's 2,201 `fdatasync` + 7 `fsync` calls versus V3's 1,108 `fsync` calls; tracing perturbs timing and these are counts, not performance measurements. GitHub CI and the manually triggered recovery-fuzz workflow passed on the implementation revision. These checks do not prove protection against physical power loss.

To repeat, build the release examples from both revisions using the same Rust toolchain and separate target directories, then run:

```sh
python3 scripts/latency_matrix.py \
  --baseline-directory /path/to/before/target/release/examples \
  --baseline-revision 9ceec73732e6f95e0af0e432b4f29e44c3088f7b \
  --candidate-directory target/release/examples \
  --directory /path/to/measurement-disk \
  --output latency.json --rounds 4
```

These are short, warm, closed-loop tests on one virtualized host. No latency SLA, coordinated-omission correction, broad feature equivalence, or universal ranking follows from them. PostgreSQL and Redis were not rerun for this optimization; their previous measurements below are historical results of the V2 engine.

## Initial local harness

Run the Rust prototype and bundled SQLite through the same small, single-process harness. Both use byte keys, the same configured value size (64 bytes by default), and per-value CRC checks. Every acknowledged prototype mutation is synchronized before return (concurrent mutations can share a sync). V3 uses a full inode `fsync` for data plus its metadata witness; V2 uses log `fdatasync` followed by witness synchronization. SQLite uses WAL, `synchronous=FULL`, autocommit, cached statements, and a 30-second busy timeout. These are not identical internal implementations or complete durability guarantees. The prototype verifies log records; SQLite has a different storage format and verification behavior.

```sh
# Arguments: backend, clients, operations/client, keys, write %, existing directory, optional value bytes.
cargo run --release --locked --example kv_bench -- prototype 4 250 250 50 .
cargo run --release --locked --example kv_bench -- sqlite 4 250 250 50 .
# For example: 8 clients, one hot key, 4 KiB values.
cargo run --release --locked --example kv_bench -- prototype 8 500 1 50 . 4096
```

Each run creates and removes a fresh temporary directory beneath the given directory; interruptions may leave a temporary directory behind. Use an appropriate measurement filesystem, not `/tmp` when it is RAM-backed. The harness initializes the data, warms up to 100 keys, and uses deterministic per-client random seeds. Value preparation is outside each operation's latency measurement but inside overall elapsed time. After timing stops and the connections close, both backends reopen and check sampled values and checksums; this is a clean reopen, not a crash test. It prints completed operations, elapsed time, throughput, separate read/write p50/p95/p99/p99.9 and maximum latencies, per-client completion and worst-case latencies, SQLite version, and configuration. An operation error fails the run rather than being omitted from the results. CI only smoke-tests that both paths execute.

This is a **closed-loop, in-process microbenchmark** with a configured fixed-size value, not a production workload. It does not capture coordinated omission, CPU/RSS or I/O metrics, cold-start latency, multi-project fairness, power-loss behavior, PostgreSQL/MongoDB, service/network overhead, or independent durability validation. Record those separately, repeat tests under controlled conditions, and do not use this narrow result as a universal database ranking.

## Loopback comparison with PostgreSQL and Redis

`scripts/network_compare.py` exercises the prototype, bundled SQLite, PostgreSQL and Redis through TCP clients on localhost. The Rust benchmark adapter exposes the prototype and SQLite to the same Python driver; it is loopback-only benchmark tooling with no authentication or service-level security. PostgreSQL and Redis use their own protocols and Python drivers, and container port forwarding introduces additional overhead. This is not an identical wire-protocol comparison.

Install the optional benchmark-only Python dependencies from `scripts/benchmark-requirements.txt`. Run disposable local PostgreSQL and Redis instances with persistent data directories on the measurement filesystem. The PostgreSQL instance must use database `benchmark`, user `postgres`, `fsync=on`, `synchronous_commit=on` and `full_page_writes=on`. Redis must use AOF with `appendonly=yes` and `appendfsync=always`. Set `EMDA_BENCH_PG_PORT`, `EMDA_BENCH_PG_PASSWORD`, and `EMDA_BENCH_REDIS_PORT` in the environment; credentials are not printed in results. The script creates and removes only its uniquely named table or keys.

```sh
cargo build --release --locked --example network_bench_server
python3 scripts/network_compare.py prototype --server target/release/examples/network_bench_server --directory . --clients 4 --operations 1000
python3 scripts/network_compare.py sqlite --server target/release/examples/network_bench_server --directory . --clients 4 --operations 1000
python3 scripts/network_compare.py postgres --directory . --clients 4 --operations 1000
python3 scripts/network_compare.py redis --directory . --clients 4 --operations 1000
```

All paths check the values and CRC32 checksums; Redis stores four extra checksum bytes with each value. The Python client uses deterministic workloads, checks all values after measurement, and fails rather than omitting an operation error. PostgreSQL and SQLite provide SQL and transactions that the prototype lacks; Redis keeps its dataset in memory and has distinct AOF behavior. Synchronization settings are not proof of identical crash or power-loss guarantees. Results are closed-loop and subject to coordinated omission, Python scheduling, cache and storage effects, and the network/container differences above. Do not rank whole database systems from this narrow byte-key workload.

The [raw new-format comparison](../benchmarks/results/2026-11-03-witness-network-comparison.json) records four runs each at one, four, and eight clients; read-only, write-only, and 4 KiB mixed workloads are included. The table shows the median run-level measurements for four clients, each issuing 1,000 operations across 250 cached keys with 64-byte values and roughly 50% writes. PostgreSQL 17.11 and Redis 7.4.12 ran in containers with data directories bind-mounted under the same `/workspace` overlay; the prototype and bundled SQLite 3.49.1 used loopback adapters on the host.

| Engine | Operations/s | Read p50 | Write p50 | Write p99 |
| --- | ---: | ---: | ---: | ---: |
| Prototype before witness | 8,651 | 0.080 ms | 0.753 ms | 1.473 ms |
| Prototype with witness | 5,338 | 0.073 ms | 1.322 ms | 2.224 ms |
| SQLite | 5,092 | 0.038 ms | 0.277 ms | 13.774 ms |
| PostgreSQL | 4,674 | 0.416 ms | 1.126 ms | 2.402 ms |
| Redis | 4,094 | 0.767 ms | 0.989 ms | 2.699 ms |

The new commit witness adds a second synchronized file and substantially increased write latency in this test. SQLite's median write was lower, while its run-level write p99 varied between 3.55 and 19.00 ms. These short, closed-loop runs include different protocols, drivers, container forwarding, and database features. They do not establish a general speed or durability ranking; the raw file contains individual results, binary hashes, settings, environment, and limits.

In a separate [process-crash check](../benchmarks/results/2026-11-03-durable-crash-checks.json), each engine acknowledged 100 writes, its benchmark server or container was killed, and the same storage was reopened. All 100 values were verified for each engine. This tests one abrupt process interruption after completed writes; it does not simulate power loss, storage reordering, or crashes at every commit boundary.

A [local restore drill](../benchmarks/results/2026-11-03-restore-drill.json) wrote a backup to a separate temporary filesystem, took the source path offline, restored 99 values and a deletion, and confirmed a later write was absent. Reproduce it with `cargo run --locked --example restore_drill -- <database-parent> <backup-parent>`. Both locations in the recorded run were on the same machine; this is not an off-site or independent failure-domain recovery drill.

## Warm-cache recovery harness

The recovery harness creates a new fixture using ordinary synchronized writes and measures reopening the same database repeatedly. `prepare` requires a new path and does not overwrite an existing store. The parent directory must already exist. A failed or interrupted preparation may leave its partial directory behind.

```sh
cargo run --release --locked --example recovery_bench -- prepare /path/to/new-fixture 100000
cargo run --release --locked --example recovery_bench -- measure /path/to/new-fixture 100000 10
# Optional final argument sets the fixed value size in bytes.
cargo run --release --locked --example recovery_bench -- prepare /path/to/large-fixture 1000 4096
cargo run --release --locked --example recovery_bench -- measure /path/to/large-fixture 1000 10 4096
```

Each open verifies every record checksum and rebuilds the index; three keys are checked after the open timer stops. The printed record count is the expected fixture size, not an independently counted number of distinct keys. Repeat measurements with the same prepared fixture and equivalent builds. These are warm-cache reopen timings: they do not measure cold storage, service wake-up, power-loss recovery, compaction, or backup/restore. The fixture remains on disk until its owner removes it.

## Large-write interference harness

The contention harness runs one client writing a large value while other clients repeatedly update independent 64-byte values. Both backends use the same checksum-verifying adapters as the key-value harness. The prototype synchronizes before returning each write; SQLite uses WAL, `synchronous=FULL`, and autocommit.

```sh
# backend, large value bytes, large writes, small clients, small writes/client, existing directory
cargo run --release --locked --example contention_bench -- prototype 8388608 32 4 1000 .
cargo run --release --locked --example contention_bench -- sqlite 8388608 32 4 1000 .
```

The harness creates and removes a temporary directory beneath the supplied directory; an interrupted run may leave it behind. Large values can consume substantial disk space: the prototype retains every update in its append-only log. The program validates the final values and checksums outside the timers. It reports latency for all small writes, for small writes that start while the large-write stream is active (including those that finish afterward), and for large writes. The overlap count may be small or zero; do not compare overlap percentiles without reporting the sample counts and duration. Preparation and final validation occur outside the timers. This closed-loop workload is intended to expose interference, not estimate service-level latency, fairness across projects, cold-storage performance, or a universal ranking.

## First recorded result

[Raw results and environment](../benchmarks/results/2026-11-03-overlay-kv-baseline.json) capture three runs per backend at revision `0bca7172cf62f619b5fa3261522c30f7940dc944`. The workload uses four clients, 250 cached keys, 64-byte values, and 1,000 operations per run with roughly half writes. It ran in a virtualized environment on an overlay filesystem whose underlying storage was not independently verified.

In these runs, prototype read p95 was 3.2–4.6 µs and SQLite read p95 was 6.1–6.3 µs. Prototype write p99 was 8.5–21.5 ms and SQLite write p99 was 0.67–1.09 ms. There were only 528 writes in each run, so the tail figures are particularly noisy; they identify a reason to profile writer contention, not a general ranking or proof of reliability. Neither backend's full durability behavior was validated, and their features and internal guarantees differ. See the raw file and limitations above before interpreting these numbers.

## Group commit comparison

The [raw comparison and environment](../benchmarks/results/2026-11-03-group-commit-comparison.json) record five mixed-workload runs per engine with eight clients, 1,000 operations per client, 250 cached keys, 64-byte values, and about 50% writes. The table shows the median of each run's measured value. The earlier engine and group-commit engine used the source revisions recorded in the file; SQLite was 3.49.1, in WAL mode with `synchronous=FULL` and autocommit.

| Measurement | Before group commit | With group commit | SQLite |
| --- | ---: | ---: | ---: |
| Mixed operations/second | 7,098 | 22,514 | 6,830 |
| Write p50 | 0.270 ms | 0.682 ms | 0.192 ms |
| Write p99 | 23.48 ms | 1.28 ms | 0.59 ms |
| Write p99.9 | 243.3 ms | 2.45 ms | 530.4 ms |

Grouping reduced the observed long waits and increased throughput in this small concurrent workload, while the typical write took longer. The p99.9 figure reflects only a few of roughly 4,000 writes per run, and the virtualized overlay filesystem's backing was not verified. These numbers do not establish durability, isolation, or performance superiority in general: SQLite supports SQL, transactions, and many features the prototype lacks. The file also includes single-client, four-client, read-only and write-only runs; process CPU and RSS include initialization and are not a standalone memory comparison. Use controlled, larger and out-of-cache workloads before drawing wider conclusions.

SQLite's [WAL documentation](https://www.sqlite.org/wal.html) describes sequential writes and reader/writer overlap. Its [`synchronous` documentation](https://www.sqlite.org/pragma.html#pragma_synchronous) states that WAL with `FULL` synchronizes after each transaction commit. The harness leaves SQLite's automatic checkpoint configuration at its default; a checkpoint can affect measured latency.

## Buffered recovery and targeted writer wake-ups

The [raw comparison and environment](../benchmarks/results/2026-11-03-recovery-and-wakeups.json) use clean, separately built binaries from the recorded revisions. Recovery runs reopen the same prepared log five times per run, with seven runs per version. The table reports the median of each run's median open time; every open verifies the record checksums and rebuilds the index.

| Fixture | Before buffered replay | Buffered replay |
| --- | ---: | ---: |
| 100,000 records, 64-byte values | 108.0 ms | 33.9 ms |
| 1,000 records, 4 KiB values | 2.11 ms | 1.34 ms |
| 32 records, 128 KiB values | 1.07 ms | 1.07 ms |
| 100 records, 64-byte values | 0.48 ms | 0.46 ms |

For the 100,000-record fixture, an additional `strace` run counted 300,005 `pread64` calls before buffering and 147 after, including the three post-open key checks. The instrumented call counts help explain the improvement; `strace` timings are not used for the table. These are warm-cache measurements on virtualized overlay storage, not cold-storage or cloud wake-up measurements. The log is still scanned in full and the index remains unbounded.

The following writer comparison uses eight clients, 250 cached keys, 64-byte values, 2,000 operations per client, and roughly 50% writes. It reports medians from seven runs per engine. The before engine already used group commit; the after engine adds targeted wake-ups and buffered recovery. SQLite 3.49.1 uses WAL, `synchronous=FULL`, and autocommit.

| Measurement | Before targeted wake-ups | After targeted wake-ups | SQLite |
| --- | ---: | ---: | ---: |
| Mixed operations/second | 21,339 | 23,770 | 7,893 |
| Write p50 | 0.739 ms | 0.661 ms | 0.178 ms |
| Write p99 | 1.367 ms | 1.215 ms | 0.547 ms |
| Write p99.9 | 2.874 ms | 2.300 ms | 16.727 ms |

SQLite's typical write latency was lower, while the prototype had higher throughput in this particular workload. SQLite implements SQL, transactions, and other features the prototype lacks; the engines' full durability behavior has not been independently compared. Tail results are especially variable: SQLite's run-level write p99.9 ranged from 1.9 to 180.2 ms. In a separate eight-client, 4 KiB-value workload, the prototype's median write p99.9 rose from 1.78 to 5.01 ms after the change despite higher throughput; the limited samples and shared virtualized machine do not establish the cause. The raw file also includes single-client, four-, 16-, and 64-client, hot-key, and write-only runs. These closed-loop, cached-data measurements do not establish a general performance, resource-efficiency, or reliability ranking.

## Writer contention and grouped append comparison

The [raw results and environment](../benchmarks/results/2026-11-03-writer-contention.json) compare the prior engine, the engine with vectored appends and shorter lock holds, and SQLite 3.49.1. Each revision used identical benchmark sources and a separate, initially empty build directory. The table reports medians across seven runs of one client writing an 8 MiB value 32 times, with four clients each writing 1,000 independent 64-byte values. Small-write timings include requests that started during the large-write stream even if they completed afterward.

| Measurement | Before | After | SQLite |
| --- | ---: | ---: | ---: |
| Small-write p50 during large-write stream | 3.040 ms | 0.701 ms | 0.182 ms |
| Small-write p99 during large-write stream | 8.130 ms | 5.789 ms | 0.813 ms |
| Small writes sampled during the stream | 245 | 702 | 4,000 |
| Large-write p50 | 4.919 ms | 5.833 ms | 21.101 ms |
| Time for the large-write stream | 175.8 ms | 223.3 ms | 1,690.9 ms |

The faster small writes coincided with slower large writes in this test. The overlap cohorts and stream durations differ: the before-engine p99 has only about two or three observations in its slowest 1% per run. The closed-loop clients do not impose an equal arrival rate, so these figures do not establish fairness or predictable tail latency. SQLite's typical small-write latency was lower; its large writes took longer in this workload. Its default automatic checkpoints and the different engines' feature sets and storage behavior affect the comparison.

The raw file includes 1 MiB interference and multiple fixed-size key-value workloads. In five 64-client runs with 64-byte values and roughly 50% writes, the prototype's median run-level write p99 fell from 2.754 ms to 2.342 ms and throughput rose from 81,333 to 88,013 operations/second. In five eight-client runs with 4 KiB values, write p99 fell from 1.312 ms to 1.224 ms. Results were not uniformly better: median write p50 in the one-client 64-byte workload rose from 0.256 ms to 0.268 ms, and eight-client 64-byte write p99 rose from 1.342 ms to 1.396 ms. The run-to-run ranges overlap and tail observations are noisy.

Separately instrumented eight-client runs counted 2,273 versus 766 `statx` calls, and 2,282 `write` calls versus 475 `writev` plus 300 `write` calls. These counts include initialization and output, and tracing changes scheduling and batch composition; the recorded tracing times are not performance measurements. All comparisons ran on a virtualized overlay filesystem whose underlying storage was not independently verified. SQLite has SQL, transactions, and other features absent from the prototype, and the engines' full durability behavior was not independently validated.

## Avoiding notifications without waiters

[Raw results](../benchmarks/results/2026-11-03-notification-comparison.json) record seven runs per configuration using 250 cached keys, 64-byte values, 1,000 operations per client, and roughly 50% writes. Builds used separate initially empty target directories. The before binary is from `8103736`; revision `7871777` changes only documentation and recorded results.

| Clients | Before ops/s | After ops/s | Before write p99 | After write p99 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 6,778 | 7,204 | 1.439 ms | 0.601 ms |
| 8 | 21,963 | 22,675 | 2.044 ms | 1.334 ms |
| 64 | 74,204 | 86,754 | 4.821 ms | 3.262 ms |

These are medians of run-level measurements on the same virtualized overlay environment, with substantial scheduling and tail variability. Single-client write p50 increased slightly from 0.231 to 0.236 ms. SQLite's single-client p50 was 0.262 ms in this sample, but its eight-client p50 remained much lower: 0.195 ms versus the prototype's 0.676 ms. This does not establish a sustained single-client advantage or universal superiority. SQLite also implements SQL and transactions absent from this prototype.

A separate instrumented single-client run counted 981 futex calls before and three after, with exactly 489 `fdatasync` calls in both runs, including initialization. The optimization skips notifications when nobody is waiting; it does not skip synchronization. Tracing affects timings, which are not used in the table. Existing failure, queue-capacity, handoff, and concurrent-history tests exercise notification correctness.

## Checkpoint reader memory and lookup measurement

The [verified block cache comparison](../benchmarks/results/2026-12-26-verified-cache/README.md)
measures embedded point reads with one or four readers on ARM64 Linux
and macOS. The largest gains came from repeatedly reading many cached
blocks. Wide random reads in a 64 MiB Linux cgroup showed no reliable gain.
The report includes the raw trial order, allocation counts and reproduction steps.

The Linux-only `index_memory_bench` and `scripts/index_memory_compare.py` compare a checkpoint-loaded writable store, a historical view and a recovered view in separate fresh processes. They prepare a disposable fixture, rotate measured order, check every returned value, report each open and point-read time and Linux process RSS, and record VM/cgroup noise. An optional witnessed log suffix adds distinct keys after the checkpoint; the historical view checks that it cannot see those keys, while the other modes check their values. Both views hold a shared lock excluding cooperating writers, and only the recovered view validates and replays the bounded suffix. RSS excludes the OS page cache and is not a memory quota. Every opening hashes the full checkpoint prefix.

For example, from the repository root, with an existing directory for temporary fixtures and a new output path:

```sh
cargo build --release --example index_memory_bench --locked
python3 scripts/index_memory_compare.py --directory /path/to/disk --output /tmp/index-memory-results.json --tail-keys 4096
```

The default cases use 10,000 and 200,000 keys, 128-byte keys, 64-byte values, no suffix, five repetitions per mode, and 16 base point reads per repetition. With a suffix, the writable store and recovered view each sample another 16 tail keys. These are warm-cache, direct API measurements on one VM, not a competitor or production comparison. `--keys`, `--key-bytes`, `--tail-keys` and `--rounds` change the workload; the modes do not offer identical recovery or concurrency behavior. Choose a real storage-backed fixture directory when measuring durable storage; `/tmp` may be memory-backed.

An initial [raw measurement](../benchmarks/results/2026-11-03-index-memory.json) on the earlier 1 MiB-block reader shows the tradeoff, using medians across five separate processes per mode:

| Keys | Opened writable store RSS | Historical view RSS | Writable median lookup | View median lookup |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 3,724 KiB | 1,380 KiB | 1.47 µs | 898 µs |
| 200,000 | 48,160 KiB | 1,384 KiB | 4.13 µs | 1,135 µs |

The fixture log and checkpoint were approximately 42.6 MB and 29.2 MB for 200,000 keys. Each view lookup read and checked its whole index block. Both initial quiet checks passed; individual samples recorded VM steal, including a short sample at 12.5%. These results expose a large lookup penalty and do not establish general performance. The initial harness read `VmHWM` after dropping the object and produced peak figures below an earlier RSS sample; those peak fields are invalid and must not be used. The current harness samples RSS while each object remains open and does not claim to measure peak memory.

A later [raw measurement](../benchmarks/results/2026-11-03-index-memory-smaller-blocks.json) uses 32 KiB verified blocks and prefix summaries, with the same fixture sizes and five repetitions per mode. The runs were separate, not paired on the same fixture:

| Keys | Earlier view median lookup | Smaller-block view median lookup | Smaller-block view RSS at open | Writable store median lookup |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 898 µs | 29.5 µs | 1,384 KiB | 1.33 µs |
| 200,000 | 1,135 µs | 30.6 µs | 1,420 KiB | 3.84 µs |

At 200,000 keys this is roughly a 37-fold reduction for the view's sampled median, while the writable store remained faster at point lookups. The view held 893 block summaries, and RSS after its sampled lookups was 1,452 KiB. Both new quiet checks passed, no cgroup throttling or direct reclaim was recorded, and the largest VM steal sample was 1.82%. These keys differ within their first 16 bytes; longer common prefixes can require extra verified block reads. This is a warm-cache result on one VM, not a general latency, memory or competitor claim.

The [recovered-view measurement](../benchmarks/results/2026-11-04-recovered-view-memory.json) adds 4,096 distinct keys in an 872,656-byte witnessed suffix after each checkpoint. Five fresh processes per mode used 128-byte keys and 64-byte values on the same virtualized overlay filesystem; all sampled values were checked. Medians are shown below:

| Base keys | Writable store RSS | Recovered view RSS | Store base lookup | Recovered base lookup | Store tail lookup | Recovered tail lookup |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10,000 | 4,948 KiB | 2,636 KiB | 1.40 µs | 29.66 µs | 0.89 µs | 1.04 µs |
| 200,000 | 49,384 KiB | 2,688 KiB | 3.88 µs | 30.61 µs | 1.29 µs | 1.33 µs |

For 200,000 base keys, median open times were 136.15 ms for the store and 106.10 ms for the recovered view; the latter retained 893 block summaries and 4,096 overlay keys. The store can write while both views are read-only and exclude cooperating writers. Base lookups in the views verify index blocks, whereas suffix lookups use the in-memory overlay. RSS is sampled after open, excludes page cache and is not peak or total memory. Both quiet checks passed; individual measurements recorded up to 14.29% VM steal in the 10,000-key case and 1.82% in the larger case, with no cgroup throttling or direct reclaim observed. The host and overlay backing remain uncontrolled. This small warm-cache sample is not a general speed, durability or memory guarantee.

## Checkpoint creation and live rollover

`scripts/checkpoint_rollover_compare.py` compares checkpoint creation by the ordinary writable store with live rollover by the checkpoint-backed writer. Both use the same fixture and each generated checkpoint must have the same digest; sampled values are checked before and after creation and again through a reopened recovered view. The timer includes validation and synchronization, plus the live view switch for `CheckpointStore`. The examples sample RSS before and after the operation and process high-water RSS while the store is open; these exclude the OS page cache and do not bound total project memory. The paths have different capabilities, and a warm-cache local test is not a competitor ranking.

```sh
cargo build --release --locked --example index_memory_bench --example checkpoint_rollover_bench
python3 scripts/checkpoint_rollover_compare.py --directory /path/to/disk --output /tmp/checkpoint-rollover-results.json
```

The defaults use 10,000 and 200,000 base keys, a 4,096-key suffix, 128-byte keys, 64-byte values and five repetitions per mode. The driver rotates measured order and records VM/cgroup noise. Fixture creation, opens and validation reads are outside the timed operation but included in the noise samples. Use a real storage-backed directory, because `/tmp` can be memory-backed.

The [local comparison](../benchmarks/results/2026-11-04-live-rollover-comparison.json) used those defaults on a virtualized overlay filesystem. Medians across five fresh processes per mode were:

| Base keys | Ordinary checkpoint time | Live rollover time | Ordinary peak process RSS | Rollover peak process RSS |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 27.50 ms | 37.81 ms | 8,116 KiB | 3,580 KiB |
| 200,000 | 364.99 ms | 471.23 ms | 97,340 KiB | 3,648 KiB |

Each pair produced identical checkpoint digests. The checkpoint-backed path used substantially less sampled process memory but was slower in this experiment; unlike ordinary checkpoint creation, its timer includes switching and verifying the new live view. Its RSS excludes page cache, and its overlay, block-directory and buffer caps are not total process-memory limits. Both quiet checks passed; individual runs recorded up to 11.67% VM steal in the small case and 5.15% in the larger case, with no cgroup throttling or direct reclaim observed. The VM host and overlay backing were not controlled, and five warm-cache runs do not establish production performance.

## Restore validation memory comparison

`scripts/backup_validation_compare.py` compares two engine revisions restoring the same verified backup. The baseline binary should be built from the earlier revision with the current `examples/backup_validation_bench.rs` copied into its source tree; the report records the supplied revision, example and binary hashes. The timer covers backup validation, copying, synchronization and publication. The example samples process RSS and peak RSS before it hashes and reopens the restored log, then checks that the full restored log matches the source and verifies sampled values. Reopening the ordinary store is outside the timer and still builds its full index.

```sh
cargo build --release --locked --example index_memory_bench --example backup_validation_bench
python3 scripts/backup_validation_compare.py --directory /path/to/disk --output /tmp/restore-results.json \
  --baseline-binary /path/to/earlier/backup_validation_bench --baseline-revision <earlier-commit>
```

The defaults use 10,000 and 200,000 base keys plus a 4,096-key suffix, 128-byte keys, 64-byte values and five fresh processes per revision. The driver alternates order and records VM/cgroup noise. RSS excludes OS page cache, and a local restore is not an off-host drill or physical power-loss test.

The [paired local results](../benchmarks/results/2026-11-04-streaming-restore-comparison.json) compare the full-index validator at `0b53c5e` with the streaming validator at `be4a0a8` on the same virtualized overlay filesystem. The baseline used the same benchmark example copied into its source tree. Medians across five fresh processes per version were:

| Base keys | Previous restore time | Streaming restore time | Previous peak process RSS | Streaming peak process RSS |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 21.68 ms | 14.61 ms | 4,812 KiB | 1,712 KiB |
| 200,000 | 300.26 ms | 190.73 ms | 49,468 KiB | 1,712 KiB |

All runs produced the same restored-log digest for each fixture and passed sampled value checks after reopening. The measured restore excludes that subsequent ordinary-store reopen, which builds a full index. Peak RSS excludes page cache and does not bound total memory. Both quiet checks passed; individual runs recorded up to 6.67% VM steal in the small case and 0.98% in the larger case, with no cgroup throttling or direct reclaim observed. Storage backing and host interference were not controlled. These warm-cache measurements do not establish production latency or off-host restore safety.

## Checkpoint-backed compaction comparison

`scripts/checkpoint_compaction_compare.py` compares the ordinary and checkpoint-backed separate-copy compactors on the same fixture. It creates a base checkpoint and a suffix that updates half of its touched keys and deletes the other half. Both outputs must have identical compacted record bytes after their unique log headers, and sampled values are checked after reopening. The checkpoint-backed operation additionally creates and verifies a checkpoint for the copy; the ordinary operation does not. Timers include copying, validation, synchronization and publication, while source opens and later sample reads are excluded. Peak process RSS excludes the OS page cache.

```sh
cargo build --release --locked --example checkpoint_compaction_bench
python3 scripts/checkpoint_compaction_compare.py --directory /path/to/disk --output /tmp/checkpoint-compaction-results.json
```

The defaults use 10,000 and 50,000 base keys, 4,096 touched suffix keys, 128-byte keys, 64-byte values and five fresh processes per mode. The driver alternates measured order and records VM/cgroup noise. These are separate-copy operations, not live in-place compaction, and the block and record limits are not total process-memory guarantees.

The [paired local results](../benchmarks/results/2026-11-04-checkpoint-compaction-comparison.json) used those defaults on a virtualized overlay filesystem. Medians across five fresh processes per mode were:

| Base keys | Ordinary compaction time | Checkpoint-backed time | Ordinary peak process RSS | Checkpoint-backed peak process RSS |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 67.66 ms | 78.13 ms | 5,872 KiB | 3,620 KiB |
| 50,000 | 388.31 ms | 407.23 ms | 24,736 KiB | 3,656 KiB |

Compacted record bytes matched in every run. The checkpoint-backed path also emitted a 7,001,092-byte checkpoint for the 50,000-key case, in addition to a 10,213,804-byte compacted log; the ordinary copy had the same log size and no checkpoint. Both quiet checks passed; individual runs recorded up to 2.22% VM steal in the smaller case and 0.94% in the larger, with no cgroup throttling or direct reclaim observed. The VM host and overlay backing were not controlled. RSS excludes page cache, and these warm-cache measurements do not establish production performance or total-memory bounds.

## Initial JSON-document comparison

The [document comparison report](DOCUMENT_COMPARISON_2026_11_04.md) records a four-round single-client baseline for the prototype, SQLite, PostgreSQL and MongoDB, including raw samples, versioned configurations and differences in adapters and guarantees. It is a small hot dataset and does not establish broader performance or reliability.

The [unique-tuple relationship comparison](../benchmarks/results/2026-11-24-unique-tuple-lookup-sqlite/README.md)
compares a bounded EMDA lookup with a SQLite partial-index left join.
Both runs verify every result and preserve all timings, the workload
source, and the SQLite plan.

The [paired tuple-encoding follow-up](../benchmarks/results/2026-11-24-tuple-encoding-pairs/README.md)
uses the same fixture to compare key buffer reuse with the prior path on
both hosts. Its archive includes every sample, build hashes and the
source patch.

## Embedded document scaling harness

`scripts/document_scale_compare.py` repeats the in-process prototype and SQLite document workload with a configurable nonempty indexed collection. The release example inserts the baseline in 32-document transactions and times create/read/replace/indexed-lookup/delete cycles for separate transient documents. After reopening, the prototype checks every baseline document and every deleted ID by primary key, then traverses the email index. SQLite checks every row and runs `integrity_check`. The script rotates engine order, validates every sample count, retains raw results and failures, and records VM/cgroup noise. Prototype log format, process high-water RSS and file sizes are recorded. Process RSS excludes page cache. Setup and verification are outside the individual operation timers but inside telemetry windows. Optionally provide `--baseline-binary /path/to/older/document_bench` to rotate an older prototype binary, the current prototype and SQLite for a before/after comparison. The workload uses a single client and a clean reopen.

Use `--compare-detailed` to rotate standard and structured document mutation
calls from the same binary alongside SQLite. Both prototype paths keep the
same synchronization; SQLite uses its own JSON adapter and WAL/FULL. This
option cannot be combined with `--compare-plans` or `--baseline-binary`.

```sh
cargo build --release --locked --example document_bench
python3 scripts/document_scale_compare.py --directory /path/on/test/filesystem \
  --binary target/release/examples/document_bench --output /tmp/document-scale.json \
  --sizes 0,100,1000,3000 --rounds 4 --cycles 100
```

A [before/after document-read run](DOCUMENT_POINT_READ_COMPARISON_2026_11_04.md) uses this harness to compare the original and two-point ordinary-store read paths across four collection sizes. It includes a separate repeat and raw samples; other document operations still use full snapshots.

The [5,000-document run](DOCUMENT_SCALE_2026_11_22.md) records four Linux ARM64 rounds per size and query variant, along with macOS reopen checks at the largest size.

## Snapshot contention harness

`examples/snapshot_contention_bench.rs` preloads an ordinary store, then runs independent conservative two-key transaction writers alongside one continuously reading client. The current harness retries only explicitly marked pre-commit transaction conflicts; the example checks every final counter and baseline value after reopening. Historical results below used a broader `WouldBlock` retry filter, which could also match an uncertain I/O error. `scripts/snapshot_contention_compare.py` rotates independently built before/after binaries, records every writer latency, and keeps a bounded reservoir of reader latencies plus the maximum across all reads. When the reservoir fills, reader percentiles are sample estimates. The compressed output records failures, order, binary hashes and VM/cgroup noise. This is a closed-loop microbenchmark, not an offered-load test, a total-memory bound, a physical power-loss test or a general database ranking.

```sh
cargo build --release --locked --example snapshot_contention_bench
python3 scripts/snapshot_contention_compare.py --directory /path/on/test/filesystem \
  --before-binary /path/to/older/snapshot_contention_bench \
  --after-binary target/release/examples/snapshot_contention_bench \
  --output /tmp/snapshot-contention.json.gz --base-keys 9000 \
  --writers 4 --operations 100 --rounds 5
```

## Checkpoint snapshot memory comparison

`examples/checkpoint_snapshot_bench.rs` opens a prepared store in a fresh Linux process, captures several snapshots, records creation times and process RSS, and checks sampled base and suffix values in each view. The ordinary mode loads and copies a bounded full index; the checkpoint mode loads a bounded suffix overlay and copies that overlay plus the checkpoint block directory. `scripts/checkpoint_snapshot_compare.py` prepares fixtures with `index_memory_bench`, alternates the supported modes, pins the benchmark and driver separately, and records source and binary hashes and VM/cgroup noise. Ordinary snapshots are omitted when their documented key or aggregate limits would reject the configuration.

```sh
cargo build --release --locked --example index_memory_bench --example checkpoint_snapshot_bench
python3 scripts/checkpoint_snapshot_compare.py --directory /workspace --output /tmp/checkpoint-snapshot-results.json
```

Defaults use 12,000 and 200,000 checkpointed keys, 4,096 suffix keys, 128-byte keys, four snapshots and five rounds. Snapshot creation times exclude store opening and fixture preparation. Process RSS and high-water RSS exclude the OS page cache and are not total-memory quotas. The benchmark does not exercise concurrent writes, physical power loss or off-host recovery.

The [recorded run](../benchmarks/results/2026-11-04-checkpoint-snapshot-comparison.json) used revision `47c74e0` and five runs per case:

| Base keys | Mode | RSS after opening | RSS after four snapshots | Median snapshot creation |
| ---: | --- | ---: | ---: | ---: |
| 12,000 | Ordinary | 5,336 KiB | 20,200 KiB | 3.88 ms |
| 12,000 | Checkpoint | 2,576 KiB | 6,436 KiB | 0.35 ms |
| 200,000 | Checkpoint | 2,640 KiB | 6,736 KiB | 0.42 ms |

Each case had 4,096 distinct suffix keys. Ordinary snapshots are omitted at 200,000 base keys because their current 16,384-key per-view cap rejects that fixture. Store opening, checkpoint hashing and suffix replay occur before the snapshot timer; median opening was 9.40 ms for the ordinary 12,000-key case, 8.11 ms for checkpoint at 12,000 keys and 107.01 ms for checkpoint at 200,000 keys. RSS includes each process's open store and snapshots, excludes OS page cache, and is not a memory quota. All quiet checks passed, no cgroup throttling or direct reclaim was recorded, and individual VM steal samples reached 5.27% across setup, measurement and cleanup. This is one warm-cache VM sample, not a general ranking or a test of concurrent writes.

## Checkpoint transaction range comparison

`examples/checkpoint_range_bench.rs` runs one-client transactions over a store of ordered keys. Each transaction reads a one-entry page from an exclusive bounded range and increments a separate counter; it verifies the first entry and checks the counter after reopening. The checkpoint read-set path captures the entire requested range before returning that page. SQLite uses a `WITHOUT ROWID` table, cached statements, WAL, `synchronous=FULL`, `BEGIN IMMEDIATE` and application-level checksums. The two engines have different isolation and locking implementations; the workload does not include a concurrent writer or measure range revalidation after an intervening write.

Build the benchmark and run it on a Linux fixture filesystem:

```sh
cargo build --release --example checkpoint_range_bench --locked
python3 scripts/checkpoint_range_compare.py --directory /workspace --output /tmp/checkpoint-range-results.json
```

The driver alternates modes, pins the benchmark and driver to separate CPUs, records operation latencies and VM/cgroup noise, and verifies each process's results. Defaults use 20,000 keys, range widths of 10, 1,000 and 10,000 keys, 100 operations and five rounds. Fixture creation, checkpoint generation, warm-up and post-reopen verification are outside the operation timer. The results are synthetic warm-cache measurements, not a general performance or durability ranking.

For a paired revision comparison, provide `--baseline-binary <path> --baseline-revision <commit>`; the driver rotates that binary with the current checkpoint and SQLite modes and records both executable hashes. The baseline revision is caller-declared and should be built with the same benchmark harness.

The [baseline run](../benchmarks/results/2026-11-04-checkpoint-range-comparison.json) used revision `3d4c498`, SQLite 3.49.1 and five runs per case. The table shows medians of run-level results:

| Requested range | Mode | Transactions/s | p50 | p99 |
| ---: | --- | ---: | ---: | ---: |
| 10 keys | Checkpoint | 2,993 | 0.31 ms | 0.63 ms |
| 10 keys | SQLite | 4,060 | 0.22 ms | 0.55 ms |
| 1,000 keys | Checkpoint | 2,495 | 0.36 ms | 0.56 ms |
| 1,000 keys | SQLite | 3,684 | 0.24 ms | 0.57 ms |
| 10,000 keys | Checkpoint | 804 | 1.20 ms | 1.57 ms |
| 10,000 keys | SQLite | 3,863 | 0.24 ms | 0.62 ms |

The checkpoint path's latency grew with the full observed range, despite returning one entry. SQLite's `BEGIN IMMEDIATE` serializes writers differently; this sample does not compare concurrent interference or establish equivalent complete durability behavior. Each p99 uses only 100 transactions per run. All quiet checks passed, no cgroup throttling or direct reclaim occurred, and individual VM steal samples reached 4% during setup, measurement and cleanup. Run ranges overlap in some cases.

The [paired packed-range follow-up](../benchmarks/results/2026-11-04-checkpoint-range-packed-comparison.json) used the same benchmark harness with baseline `3d4c498`, packed implementation `69c3e5e`, SQLite 3.49.1 and five runs per case:

| Requested range | Mode | Transactions/s | p50 | p99 |
| ---: | --- | ---: | ---: | ---: |
| 10 keys | Baseline | 3,040 | 0.291 ms | 0.760 ms |
| 10 keys | Packed | 3,170 | 0.296 ms | 0.548 ms |
| 10 keys | SQLite | 3,586 | 0.252 ms | 0.433 ms |
| 1,000 keys | Baseline | 2,468 | 0.386 ms | 0.668 ms |
| 1,000 keys | Packed | 2,914 | 0.327 ms | 0.502 ms |
| 1,000 keys | SQLite | 3,523 | 0.259 ms | 0.487 ms |
| 10,000 keys | Baseline | 851 | 1.145 ms | 1.516 ms |
| 10,000 keys | Packed | 1,322 | 0.751 ms | 1.026 ms |
| 10,000 keys | SQLite | 3,556 | 0.237 ms | 0.543 ms |

For 10,000 keys, median latency fell about 34% and throughput rose about 55% in this sample. SQLite remained faster, and small-range run distributions overlap. Each p99 uses only 100 transactions per run. All quiet checks passed, no cgroup throttling or direct reclaim was recorded, and individual VM steal samples reached 5.89% across setup, measurement and cleanup. These measurements exclude checkpoint creation and do not exercise concurrent range revalidation or physical power loss.

## Concurrent document updates and indexed reads

The [contention runner](../scripts/document_contention_compare.py) preloads the
same documents in every engine. Each client repeatedly replaces its own
document by primary ID, then looks it up through the unique email index. Every
lookup checks the returned ID and decoded document. Each run reopens the
embedded store or cleanly restarts its disposable server, then verifies the
complete primary state and every current email mapping.

On Linux, build `document_contention_bench` in release mode. Use the pinned
drivers and disposable Docker images from the
[comparison workflow](../.github/workflows/compound-range-smoke.yml) for
PostgreSQL and MongoDB. Choose disjoint CPU sets visible to your process.
Omit the CPU arguments to run only the embedded engines.

```sh
cargo build --release --locked --example document_contention_bench
case_dir=/tmp/emda-document-contention-measured
python3 -m scripts.benchmarks.record_case \
  --directory "$case_dir" --case document-contention-measured -- \
  python3 scripts/document_contention_compare.py \
    --directory /tmp --binary target/release/examples/document_contention_bench \
    --output "$case_dir/samples.json.gz" --source-revision "$(git rev-parse HEAD)" \
    --driver-cpus 0-1 --server-cpus 2-3 --clients 1,2,4,8 \
    --rounds 5 --cycles 100 --documents 500
```

SQLite uses WAL with `synchronous=FULL`. PostgreSQL verifies that fsync,
synchronous commit and full-page writes are enabled. MongoDB uses an
acknowledged journaled write on one node. The same operation and verification
workload runs against each engine. The Python server clients include loopback,
driver and result-decoding costs. The Rust embedded paths run in process.

The report includes every client's raw update and lookup latencies, retry
counts, engine settings, query plans where available, and VM noise.
Embedded RSS and subprocess CPU include setup and verification. Server-side
Linux cgroup CPU, memory and I/O snapshots bracket timed client work when
available. Cgroup memory includes file cache, and Python client RSS samples
are process snapshots. These metrics have different scopes. No run targets
physical power loss or off-host restore.

## Two-key transaction comparison

`examples/transaction_bench.rs` runs serializable read-modify-write transactions that read, check and increment two matching counters. It checks the final counters after reopening. The `conservative`, `readset` and opt-in `readset-fifo` modes use the ordinary store's transaction validators; `checkpoint` uses the checkpoint-backed store's conservative transactions and `checkpoint-fifo` queues its callbacks and commits in FIFO order. `checkpoint-readset` and `checkpoint-readset-fifo` enable checkpoint point read-set validation without or with FIFO admission. Each prototype mode explicitly retries conflicts. `sqlite` uses separate connections, WAL, `synchronous=FULL`, `BEGIN IMMEDIATE` and application-level value checksums. SQLite's internal busy waiting contributes to latency but is not counted as a retry. The shared workload makes all clients update the same pair; the disjoint workload gives each client a different pair. Earlier recorded runs predate the checkpoint option.

On Linux, build and run with an existing fixture directory and a new output path:

```sh
cargo build --release --example transaction_bench --locked
python3 scripts/transaction_compare.py --directory /workspace --output /tmp/transaction-results.json
```

The runner rotates backend order and records every successful operation's latency, per-client conflicts, total elapsed time, source and binary hashes, and VM/cgroup noise. Defaults are 1, 4 and 8 clients, 100 operations per client, five repetitions per mode and workload; `--modes checkpoint,conservative,sqlite` selects a subset. Checkpoint creation and backend initialization occur outside the timed workload. These are synthetic closed-loop direct API measurements, not PostgreSQL or MongoDB transaction comparisons. The engines' implementation details and complete durability behavior differ, so results do not establish a general performance or reliability ranking.

The [recorded run](../benchmarks/results/2026-11-04-transaction-comparison.json) used revision `54f7afe`, SQLite 3.49.1 and five repetitions for each configuration. The table reports medians of run-level results; conflict counts include retries across all clients in one run.

| Workload | Clients | Mode | Transactions/s | p99 latency | Maximum latency | Conflicts |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| Disjoint | 4 | Conservative | 3,391 | 2.29 ms | 83.3 ms | 37 |
| Disjoint | 4 | Read set | 3,566 | 16.75 ms | 58.9 ms | 0 |
| Disjoint | 4 | SQLite | 2,369 | 0.83 ms | 129.8 ms | — |
| Disjoint | 8 | Conservative | 3,344 | 31.81 ms | 183.2 ms | 114 |
| Disjoint | 8 | Read set | 3,280 | 46.79 ms | 166.0 ms | 0 |
| Disjoint | 8 | SQLite | 1,714 | 2.23 ms | 430.7 ms | — |
| Shared | 8 | Conservative | 3,503 | 32.63 ms | 158.7 ms | 113 |
| Shared | 8 | Read set | 3,419 | 44.62 ms | 197.4 ms | 151 |
| Shared | 8 | SQLite | 1,705 | 1.20 ms | 430.6 ms | — |

Read-set validation removed the observed disjoint-key conflicts, but did not improve eight-client throughput or tail latency in this sample. Both prototype modes had substantially higher p99 than SQLite, while SQLite's worst observed operation in each run was longer. SQLite's busy waits are not counted as conflicts. The p99 for eight clients is based on 800 operations per run, and the run-level ranges are wide: disjoint read-set p99 ranged from 23.6 to 83.9 ms. All quiet checks passed, no cgroup throttling or direct reclaim was recorded, and individual VM steal samples reached 5.91% during setup, measurement and cleanup. This points to a need to investigate writer admission and fairness; it does not prove the cause or establish a general ranking.

An independent [follow-up run](../benchmarks/results/2026-11-04-transaction-fifo-comparison.json) includes the opt-in FIFO mode alongside the unchanged transaction modes and SQLite. The table shows eight clients and medians of five runs per mode:

| Workload | Mode | Transactions/s | p50 | p99 | Maximum | Conflicts |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Disjoint | Conservative | 3,562 | 0.25 ms | 45.18 ms | 188.2 ms | 171 |
| Disjoint | Read set | 3,554 | 0.28 ms | 31.64 ms | 98.8 ms | 0 |
| Disjoint | Read set + FIFO | 3,313 | 2.34 ms | 3.60 ms | 4.3 ms | 0 |
| Disjoint | SQLite | 1,722 | 0.31 ms | 3.88 ms | 430.5 ms | — |
| Shared | Conservative | 3,578 | 0.25 ms | 36.03 ms | 187.4 ms | 128 |
| Shared | Read set | 3,610 | 0.25 ms | 32.31 ms | 190.3 ms | 117 |
| Shared | Read set + FIFO | 2,790 | 0.34 ms | 30.69 ms | 255.4 ms | 2,935 |
| Shared | SQLite | 1,699 | 0.34 ms | 3.08 ms | 430.9 ms | — |

For disjoint keys, FIFO reduced the sampled p99 and maximum while raising median latency and lowering throughput. For shared keys it caused far more retries and lower throughput; it should not be assumed faster. The disjoint FIFO p99 ranged from 2.94 to 4.33 ms and SQLite's from 1.05 to 34.03 ms, so the small observed median difference is not evidence of a sustained advantage. Each p99 uses 800 operations per run. All quiet checks passed, no cgroup throttling or direct reclaim was recorded, and individual VM steal samples reached 6.67% during setup, measurement and cleanup. As above, SQLite busy waits are not counted as conflicts, and these are one-VM measurements rather than a general ranking.

A [checkpoint-backed transaction comparison](../benchmarks/results/2026-11-04-checkpoint-transaction-comparison.json) used revision `2e8e707`, SQLite 3.49.1 and five runs per case. The table shows eight clients and medians of run-level results:

| Workload | Mode | Transactions/s | p50 | p99 | Conflicts |
| --- | --- | ---: | ---: | ---: | ---: |
| Disjoint | Checkpoint | 3,573 | 0.72 ms | 19.13 ms | 57 |
| Disjoint | Ordinary conservative | 3,499 | 0.24 ms | 35.27 ms | 136 |
| Disjoint | SQLite | 1,707 | 0.32 ms | 2.40 ms | — |
| Shared | Checkpoint | 3,621 | 0.76 ms | 27.52 ms | 64 |
| Shared | Ordinary conservative | 3,617 | 0.24 ms | 28.95 ms | 130 |
| Shared | SQLite | 1,747 | 0.24 ms | 1.19 ms | — |

The checkpoint path's throughput was higher than SQLite's for this workload, but its sampled median and p99 latencies were higher. SQLite busy waits are included in latency but do not appear as conflict counts. The p99 is based on 800 completed transactions per run. All quiet checks passed, no cgroup throttling or direct reclaim was recorded, and individual VM steal samples reached 5.62% across setup, measurement and cleanup. The result uses a small, warm-cache data set on one VM; it excludes checkpoint creation from timing and does not establish a general ranking or a durability guarantee.

The [FIFO follow-up](../benchmarks/results/2026-11-04-checkpoint-fifo-comparison.json) used revision `9b8d379`, SQLite 3.49.1 and five runs per case. It compares the default checkpoint transaction with the optional queue, which serializes participating callbacks and commits. Eight-client medians were:

| Workload | Mode | Transactions/s | p50 | p99 | Conflicts |
| --- | --- | ---: | ---: | ---: | ---: |
| Disjoint | Checkpoint | 3,462 | 0.77 ms | 26.51 ms | 110 |
| Disjoint | Checkpoint FIFO | 3,305 | 2.34 ms | 4.62 ms | 0 |
| Disjoint | SQLite | 1,707 | 0.33 ms | 1.53 ms | — |
| Shared | Checkpoint | 3,646 | 0.72 ms | 25.75 ms | 84 |
| Shared | Checkpoint FIFO | 3,496 | 2.20 ms | 4.66 ms | 0 |
| Shared | SQLite | 1,746 | 0.24 ms | 1.72 ms | — |

FIFO reduced sampled p99 and retries at the cost of higher median latency and slightly lower throughput. Its queue contains only participating transactions; a slow callback delays other participants and nonparticipating writes can still cause conflicts. SQLite's busy waits are included in latency, not conflict counts. Each p99 uses 800 operations per run. All quiet checks passed, no cgroup throttling or direct reclaim was recorded, and individual VM steal samples reached 5.89% across setup, measurement and cleanup. These synthetic results are limited to one VM, small warm-cache data, and the specified transaction workload.

The [point read-set follow-up](../benchmarks/results/2026-11-04-checkpoint-readset-comparison.json) used revision `1f543d4`, SQLite 3.49.1 and five runs per case. Eight-client medians were:

| Workload | Mode | Transactions/s | p50 | p99 | Conflicts |
| --- | --- | ---: | ---: | ---: | ---: |
| Disjoint | Checkpoint | 3,503 | 0.76 ms | 25.32 ms | 192 |
| Disjoint | Checkpoint read set | 3,565 | 0.79 ms | 23.90 ms | 0 |
| Disjoint | Read set + FIFO | 3,135 | 2.36 ms | 4.99 ms | 0 |
| Disjoint | SQLite | 1,748 | 0.25 ms | 3.03 ms | — |
| Shared | Checkpoint | 3,548 | 0.69 ms | 33.65 ms | 77 |
| Shared | Checkpoint read set | 3,332 | 0.75 ms | 19.06 ms | 310 |
| Shared | Read set + FIFO | 3,296 | 2.33 ms | 4.07 ms | 0 |
| Shared | SQLite | 1,750 | 0.25 ms | 1.21 ms | — |

Point read-set validation eliminated sampled disjoint-key conflicts but did not eliminate high p99 latency without FIFO. The shared-key results show more retries for the read-set mode. SQLite busy waits are included in latency but not counted as conflicts. Each p99 uses 800 transactions per run; all quiet checks passed and no cgroup throttling or direct reclaim was recorded, but individual VM steal samples reached 20% across setup, measurement and cleanup. One-client and four-client run ranges were wide. These are small warm-cache VM measurements and do not establish a general performance or durability ranking.

A [macOS comparison with PostgreSQL](../benchmarks/results/2026-11-26-transaction-engine-comparison/README.md) reran the workload after pipelined ordinary-store commit. It flushed the drive cache on every engine: Rust's `F_FULLFSYNC`, SQLite `fullfsync=ON` (the harness now sets it; it has no effect on Linux) and PostgreSQL 17 `SERIALIZABLE` with `wal_sync_method=fsync_writethrough`. With 8 disjoint clients, ordinary read-set transactions reached 642 to 1,114 per second, PostgreSQL 1,254 to 2,766 and SQLite 261 to 487. Checkpoint-backed transactions stayed near 180 to 260, because that path has no group commit. With one client, EMDA's two flushes per V2 commit made it slower than both alternatives. Under a single shared pair, EMDA and PostgreSQL retried heavily with p99 of hundreds of milliseconds, while SQLite's serialized writers did not conflict. The run also records reopen times and resident memory at a small scale. It is one host with three trials per case.

## Live-key byte limit comparison

`scripts/key_byte_limit_compare.py` alternates the uncapped engine and the per-open live-key byte cap with one and four clients, using mixed and write-only workloads against 16 existing eight-byte keys. An optional baseline binary and revision add a third, rotated comparison. Each run uses the same synchronized write path, and the benchmark checks sampled values after reopening. The cap covers exactly the existing keys; it does not measure insertion or quota rejection. Runs report per-run latency percentiles and VM/cgroup noise. The filesystem and device determine what synchronization means in practice.

The same driver accepts `--cap log` to compare the per-open log-length cap. That workload budgets enough log space for initialization and a write on every measured operation, so it measures reservation and synchronization under contention rather than quota rejection.

The [paired log-cap run](../benchmarks/results/2026-11-04-log-limit-grouped.json) uses seven runs per variant on the workspace overlay filesystem. The baseline engine is revision `cd15881`; its source archive used the same benchmark example copied from the current revision, so the harness is identical while the engine differs. With four clients and 50% writes, median capped throughput rose from 6,976 to 13,968 operations/s and median write p99 fell from 15.46 to 1.00 ms; median write p50 rose from 0.27 to 0.47 ms. With four clients and 100% writes, capped throughput rose from 3,736 to 7,636 operations/s and p99 fell from 1.84 to 1.05 ms; p50 rose from 0.26 to 0.46 ms. Current uncapped throughput was 14,065 and 7,824 operations/s respectively. One-client write-only medians were 3,903 before and 3,976 after, with wide ranges. All quiet checks passed, no cgroup throttling or direct reclaim occurred, and individual VM steal samples reached 6.67% across setup, measurement and cleanup. The workload updates existing keys and does not test quota rejection or physical power loss; these figures do not establish a general ranking.

The [baseline](../benchmarks/results/2026-11-04-key-byte-limit-baseline.json) used seven runs per mode on the workspace overlay filesystem. With four clients and 50% writes, median throughput was 14,150 operations/s uncapped and 6,771 with the cap; median write p99 was 1.06 ms and 14.92 ms respectively. With four clients and 100% writes, throughput was 7,542 and 3,649 operations/s, and write p99 was 1.04 and 2.03 ms. One-client write-only medians were 3,778 and 3,816 operations/s. Capped writes in this revision all serialize, while uncapped writes can share syncs; these measurements motivate improving admission without relaxing the cap or write guarantees. All quiet checks passed, no cgroup throttling or direct reclaim occurred during runs, and individual VM steal samples reached 5.56% across setup, measurement and cleanup. These small warm-cache results are not a general performance ranking.

The [paired follow-up](../benchmarks/results/2026-11-04-key-byte-limit-grouped.json) alternates the exact baseline binary, the grouped capped path and the current uncapped path on the same overlay filesystem, with seven runs per variant. For four clients and 50% writes, median capped throughput rose from 5,962 to 13,382 operations/s and median write p99 fell from 24.70 to 1.49 ms; median write p50 rose from 0.29 to 0.48 ms. For four clients and 100% writes, capped throughput rose from 3,085 to 6,957 operations/s and write p99 fell from 9.73 to 1.45 ms; p50 rose from 0.27 to 0.47 ms. The current uncapped medians were 13,218 and 7,108 operations/s respectively. In the one-client write-only case, capped throughput was 3,969 before and 3,788 after. All quiet checks passed, no cgroup throttling or direct reclaim occurred during runs, and individual VM steal samples reached 20.59% across setup, measurement and cleanup. Ranges overlap in some cases, and the small workload uses only existing keys; these figures are not a general ranking or a test of inserts, deletes, power-loss behavior or production storage.

## Separate-copy compaction comparison

`examples/compaction_bench.rs` prepares a synthetic store with 64-byte values, overwrites half of its keys, deletes one eighth, times a verified `compact_to` operation and checks selected live and deleted values after reopening the copy. `scripts/compaction_compare.py` alternates two separately built binaries across fresh fixtures, records each run and VM/cgroup noise, and reports medians and ranges. This measures separate-copy compaction, which blocks source mutations; it does not measure online compaction or physical power-loss behavior.

A [later paired run](../benchmarks/results/2026-11-04-staging-overhead.json) compares the versioned staging ownership and cleanup implementation against its immediate predecessor. **This run used `/tmp` on tmpfs, so its synchronization timings do not represent durable storage.** With seven runs per version, median compaction for 200 source keys was 673 µs before and 678 µs after; for 5,000 source keys it was 8.11 ms before and 8.33 ms after. Ranges overlap in both cases. The new implementation adds marker-file and parent-directory synchronization before staging; this small VM sample does not reliably establish its overhead on other filesystems or hardware. Both quiet checks passed, with no cgroup throttling or direct reclaim during recorded runs, but individual VM steal samples reached 25% during whole-process setup, measurement and cleanup.

An [additional paired run](../benchmarks/results/2026-11-04-staging-overhead-overlay.json) used the workspace overlay filesystem, also with seven runs per revision. Median compaction for 200 keys was 4.32 ms before and 4.59 ms after; for 5,000 keys it was 32.65 ms before and 30.34 ms after. Ranges overlap, so these results do not isolate a reliable cost. Both quiet checks passed, no cgroup throttling or direct reclaim occurred, and VM steal samples reached 4.17% across setup, measurement and cleanup. Neither run validates physical power-loss behavior.

Build each revision in its own clean checkout and empty `CARGO_TARGET_DIR`. From the driver checkout, provide both binaries, their revisions, an existing temporary-fixture directory and a new result path:

```sh
python3 scripts/compaction_compare.py --directory /workspace --output /tmp/compaction-results.json \
  --before-binary /tmp/build-before/release/examples/compaction_bench --before-revision <before-commit> \
  --after-binary /tmp/build-after/release/examples/compaction_bench --after-revision <after-commit>
```

Each revision must contain the same benchmark example. Binary hashes are recorded, but the revision-to-binary association is supplied by the caller. The defaults use 200 and 5,000 source keys and five repetitions per version.

The [recorded comparison](../benchmarks/results/2026-11-03-compaction-grouped.json) builds revisions `c4c73e1` and `af617d6` in separate clean worktrees and empty target directories, then alternates their binaries across fresh fixtures. The candidate groups ordinary records before synchronization and still reopens and verifies the target before publication.

| Source keys | Live keys | Before median (range) | Grouped median (range) |
| ---: | ---: | ---: | ---: |
| 200 | 175 | 46.1 ms (45.0–55.5 ms) | 4.11 ms (3.50–10.68 ms) |
| 5,000 | 4,375 | 1,169.5 ms (1,120.7–1,186.2 ms) | 29.63 ms (26.49–30.84 ms) |

For 5,000 source keys, both versions produced a 406,903-byte compacted log from a 716,095-byte source log. The grouped median was approximately 39 times faster in this sample. Both quiet checks passed; the VM recorded no cgroup throttling or direct reclaim, with individual steal samples up to 4.35% during fixture setup, measurement and cleanup. These are five warm-cache runs on one virtualized filesystem, with 64-byte values and selected content checks. They do not establish power-loss safety, online compaction performance, or a competitor ranking.

## Managed checkpoint handoff (2026-11-04)

Revision `e309ddd` compares the existing checkpoint-backed live rollover with the opt-in managed rollover, which additionally persists and synchronizes its selection and directory ancestry. The benchmark checks that checkpoint digests agree, reopens each result, checks sampled values, and cleans up only its own disposable files. It uses a warm overlay filesystem on one Linux VM, 32-byte keys, 64-byte values, 1,024 suffix keys and one client. A longer [repeat](../benchmarks/results/2026-11-04-managed-rollover-repeat.json) ran each method ten times:

| Base keys | Unmanaged median (range) | Managed median (range) |
| ---: | ---: | ---: |
| 10,000 | 12.46 ms (12.17–20.00 ms) | 16.07 ms (14.65–22.10 ms) |
| 50,000 | 56.06 ms (49.89–82.43 ms) | 57.49 ms (52.28–194.55 ms) |

The timer includes validation, synchronization and switching, but excludes opening and post-operation verification. Unmanaged rollover requires the caller to persist and select the digest separately; that external work is not included, so these are not equivalent end-to-end durability workflows. Both repeat quiet checks passed, but VM-wide short-interval CPU steal reached 6.25% and 27.13% respectively, with one managed 50,000-key outlier. A separate [five-run comparison](../benchmarks/results/2026-11-04-managed-rollover-comparison.json) had a failed 50,000-key quiet check and up to 50% sampled steal. These are noisy single-machine measurements, not production or competitor rankings, and do not measure physical power-loss behavior. Further profiling should investigate handoff latency without weakening synchronization.

Revision `db6d25e` also synchronizes destination directory ancestry for unmanaged checkpoint publication. A [new comparison](../benchmarks/results/2026-11-04-publication-rollover-comparison.json) used the same fixture sizes and ten runs per method:

| Base keys | Unmanaged median (range) | Managed median (range) |
| ---: | ---: | ---: |
| 10,000 | 12.81 ms (12.20–13.37 ms) | 14.68 ms (14.18–16.67 ms) |
| 50,000 | 50.55 ms (49.71–52.47 ms) | 53.37 ms (52.37–57.00 ms) |

Both quiet checks passed. The highest short-interval VM-wide steal samples were 7.69% and 2.56% for the respective sizes; the 10,000-key case also recorded up to 7.69% I/O wait. These single-VM results remain limited by short runs and do not include externally persisting the unmanaged digest.

Reproduce with:

```sh
cargo build --release --locked --example checkpoint_rollover_bench --example index_memory_bench
python3 scripts/checkpoint_rollover_compare.py --directory /path/to/disposable-fixtures --output /path/to/new-result.json --rounds 10 --keys 10000,50000 --key-bytes 32 --tail-keys 1024 --managed
```

For a before/after comparison of managed rollover, build the same benchmark
examples against both revisions in separate target directories, then use
`scripts/managed_rollover_before_after.py` with `--baseline-binary`,
`--baseline-revision`, `--binary`, `--prepare-binary`, `--directory` and a
new `--output` path. It alternates the binaries on the same verified fixture,
checks checkpoint digests and sampled reopened values, and records failures and
VM telemetry. The baseline revision is supplied by the caller.

The [manual reader latency](../benchmarks/results/2026-11-23-manual-rollover-readers/README.md)
and [automatic reader latency](../benchmarks/results/2026-11-23-automatic-rollover-readers/README.md)
studies measure a concurrent point reader on macOS APFS and Linux ext4.
They report paired results, overall rollover time and verified checkpoint output.

## Comparators

Start with PostgreSQL, SQLite, and Turso Database on the same machine where their supported operations and safety settings are comparable. Later compare PostgreSQL- and MongoDB-compatible operations, then hosted APIs such as Neon, Cloudflare D1, and MongoDB Atlas as a separate category. An embedded function call is not equivalent to a remote authenticated API request.

## Workloads

- Single-key read, insert, overwrite, delete, and atomic increment once supported.
- Uniform and hot-key traffic; independent-key and same-key concurrent writes.
- Read-heavy, balanced read/update, and write-heavy mixes. Use [YCSB's published workload definitions](https://github.com/brianfrankcooper/YCSB/wiki/Core-Workloads) where compatible.
- Datasets that fit in cache and datasets that exceed available memory; varied key/value sizes and project counts.
- Warm operation, cold reopen, burst traffic, noisy neighbors, and bounded overload.
- Corrupt/truncated files, process termination, recovery, and backup/restore correctness.
- Deterministic fault injection and replay of synthetic or explicitly permitted, privacy-reviewed traces; check correctness as well as timing on each replay.
- Relational transactions and document queries only when the candidate actually implements equivalent semantics. [TPC-C](https://www.tpc.org/tpcc/) is a later transactional reference; do not label a partial imitation an official TPC-C result.

## Measurement and fairness

Record code revision, engine versions, compiler settings, hardware, filesystem, memory limits, network path, dataset, query/index definitions, durability and replication settings, warm-up, concurrency, and repetitions. Report throughput, p50/p95/p99 latency, failures and timeouts, CPU, memory, disk I/O, recovery time, and correctness. Include bounded offered load and overload behavior, not only successful requests; avoid coordinated omission when assessing tail latency. Compare the same operation and consistency/durability guarantees, and report configuration differences instead of disabling safety to win a benchmark.

Build each source checkout with a fresh, empty `CARGO_TARGET_DIR`; sharing or copying build directories across checkouts can reuse artifacts from the wrong source. Package-only cleanup may leave example binaries behind. Record the clean source revision and resulting binary hash for each comparison, and use the same benchmark harness and workload in each build.

Publish the benchmark code, commands, raw results, and analysis. CI should check benchmark tooling for correctness, not enforce noisy shared-runner performance thresholds. Hardware-specific optimizations require a portable fallback and equivalent behavior tests.

## Online retired-log reclamation harness

`examples/online_reclaim_bench.rs` builds a disposable store containing 64-byte values, overwrites half its keys and deletes one eighth, then performs guarded online compaction while either retaining or explicitly reclaiming the previous store. It checks every remaining value, deleted keys, log lengths, staging cleanup and recovery after reopening. `scripts/online_reclaim_compare.py` alternates the modes, pins the benchmark and driver to separate CPUs, and records VM/cgroup noise, source revision and binary hash.

```sh
cargo build --locked --release --example online_reclaim_bench
python3 scripts/online_reclaim_compare.py \
  --directory /path/to/disposable-parent \
  --binary target/release/examples/online_reclaim_bench \
  --output results.json --keys 200,5000 --rounds 5
```

The timing includes verification, copying, synchronization, handoff and any reclamation. It excludes fixture setup and reopening checks, which are included in noise telemetry. Reported log file lengths are not allocated blocks or total disk use. This single-client, warm-cache fixture does not measure concurrent-client pause distributions, background scheduling, physical power loss or off-host recovery.

### Nonunique document equality-query comparison

The [`nonunique_query_bench`](../examples/nonunique_query_bench.rs) and [`nonunique_query_compare.py`](../scripts/nonunique_query_compare.py) harness compare an ordinary-store collection scan and the opt-in nonunique equality-index planner with SQLite JSON expression-index and forced primary-table scan queries. Each variant returns IDs and decoded JSON and is checked against the same expected rows on every iteration. The benchmark rotates variant order, reopens and verifies the full datasets, and verifies SQLite's WAL/FULL settings, integrity and index plan. Setup, verification and both datasets contribute to the recorded process high-water RSS and system telemetry but are outside the operation timers. This is a single-client, hot-read workload, not a concurrency, durability or universal-ranking claim.

```sh
cargo build --release --locked --example nonunique_query_bench
python3 scripts/nonunique_query_compare.py --directory /path/to/test-filesystem \
  --binary target/release/examples/nonunique_query_bench --output /path/to/new-result.json \
  --cases 100:10,1000:10,1000:100 --rounds 4 --cycles 50
```

The report retains every timing sample, run order, hashes, affinity, pre-run noise observations and post-run telemetry. At least two allowed CPUs and a new output path are required. `DOCUMENTS:MATCHES` cases are capped at 1,024 documents and 256 matches; the VM, caches and underlying storage still affect results.

### Document scalar range-query comparison

The [`range_query_bench`](../examples/range_query_bench.rs) uses the same comparison runner for a numeric greater-or-equal range. Index values are in reverse ID order, so the prototype planner must restore ID order and SQLite may sort the indexed result. SQLite's indexed comparison explicitly selects `docs_number`; the runner verifies that plan, forces and checks the primary-table scan, validates every returned ID and decoded JSON value, and reopens and verifies both data sets. The same single-client, hot-cache, resource and durability limitations apply.

```sh
cargo build --release --locked --example range_query_bench
python3 scripts/nonunique_query_compare.py --directory /path/to/test-filesystem \
  --binary target/release/examples/range_query_bench --index-name docs_number \
  --output /path/to/new-range-result.json --cases 100:10,1000:10,1000:100 \
  --rounds 4 --cycles 50
```

### Compound document equality-query comparison

The [`compound_query_bench`](../examples/compound_query_bench.rs) uses the same comparison runner for equality on both fields of a two-field, nonunique index. The SQLite expression index and primary-table scan are explicitly selected and their plans verified. Both databases return and validate the same IDs and decoded JSON, then reopen and verify the full data sets. The same single-client, hot-cache, resource and durability limitations apply.

```sh
cargo build --release --locked --example compound_query_bench
python3 scripts/nonunique_query_compare.py --directory /path/to/test-filesystem \
  --binary target/release/examples/compound_query_bench --index-name docs_pair \
  --output /path/to/new-compound-result.json --cases 100:10,1000:10,1000:100 \
  --rounds 4 --cycles 50
```

### Partial document equality-query comparison

The [`partial_query_bench`](../examples/partial_query_bench.rs) compares a nonunique partial index with collection and SQLite scans. Some inactive rows share the indexed value. SQLite plans are explicitly selected and checked; each result and the complete reopened data sets are verified. See the [report](PARTIAL_QUERY_COMPARISON_2026_11_04.md) for the observed execution-order effect and limitations.

```sh
cargo build --release --locked --example partial_query_bench
python3 scripts/nonunique_query_compare.py --directory /path/to/test-filesystem \
  --binary target/release/examples/partial_query_bench --index-name docs_partial \
  --output /path/to/new-partial-result.json --cases 100:10,1000:10,1000:100 \
  --rounds 4 --cycles 50
```

### Compound equality-prefix and range comparison

The GitHub Actions workflow runs a small check on code changes. To run the
full comparison on the pinned hosted environment, dispatch the measured mode.

```sh
gh workflow run compound-range-smoke.yml --ref main -f comparison_scale=measured
```

Measured mode uses four fresh rounds and fifty timed queries per path for the
100/10, 1,000/10, and 1,000/100 document/match cases. The comparison artifact
includes the raw timings, plans, result verification, and environment.
The [current-revision report](../benchmarks/results/2026-11-24-document-current/README.md)
preserves a successful measured run and extends the separate durable
document contention comparison against SQLite to eight clients.

[`compound_range_query_bench`](../examples/compound_range_query_bench.rs) compares an equality prefix plus a scalar range on a two-field nonunique index, with complete result and reopen checks. The SQLite expression-index and primary-table paths are explicitly selected; its complete explain plan is recorded. The [external comparison runner](../scripts/compound_range_external_compare.py) adds PostgreSQL JSONB and MongoDB documents using local disposable containers and pinned Python drivers. PostgreSQL disables sequential and ordinary index scans to obtain a checked bitmap path; MongoDB receives an index hint. Rust prototype/SQLite queries are in-process and interleaved, while PostgreSQL/MongoDB use Python drivers over loopback and are measured separately. Treat these differences, setup costs and durability settings as part of the result.

Install the relevant pinned optional packages from `scripts/benchmark-requirements.txt` in a dedicated Python environment and make the recorded PostgreSQL and MongoDB Docker images available locally. The runner pulls no images and removes only its own labelled temporary containers and data directories. For example:

```sh
cargo build --release --locked --example compound_range_query_bench
python3 scripts/compound_range_external_compare.py --directory /path/to/test-filesystem \
  --binary target/release/examples/compound_range_query_bench \
  --output /path/to/new-compound-range-result.json --cases 100:10,1000:10,1000:100 \
  --driver-cpus 0 --server-cpus 1-3 --rounds 4 --cycles 50
```

Use CPU sets available in the current environment. Results do not cover concurrent clients, cold-cache behavior, independent restores or physical power loss.
A [cross-engine smoke workflow](../.github/workflows/compound-range-smoke.yml) runs for relevant pushes and pull requests, or manually; it pulls pinned disposable-server images on the GitHub runner and preserves the report. GitHub's Ubuntu 24.04 image ran Linux 7.0.0 in a [failed smoke run](https://github.com/Eta06/EMDA-DB/actions/runs/41895385437); MongoDB refused to start because of its [documented kernel incompatibility](https://jira.mongodb.org/browse/SERVER-121912). The smoke job uses Ubuntu 22.04 while that hosted image remains supported and retains MongoDB's startup protection. The [subsequent hosted run](https://github.com/Eta06/EMDA-DB/actions/runs/41895924547) passed six verified runs on Linux 6.8.0. The report records the actual kernel. If a server exits or does not become ready, the runner reports its state and recent logs, with its generated PostgreSQL password redacted. These diagnostics concern disposable benchmark data only.

### Two-value membership union

[`membership_union_bench`](../examples/membership_union_bench.rs) uses the shared nonunique-query harness to verify two populated scalar groups, comparing a prototype collection scan and index union with SQLite's primary-table scan and expression index. The [comparison report](MEMBERSHIP_UNION_COMPARISON_2026_11_04.md) records repeated results and limitations. For a new run, build the example in release mode and pass `--membership` to [`nonunique_query_compare.py`](../scripts/nonunique_query_compare.py); its workload-identity check rejects the equality benchmark when membership was requested. The ordinary equality benchmark and membership benchmark share setup and result verification.

The [membership within indexed ranges study](../benchmarks/results/2026-11-23-document-range-membership/README.md)
compares sparse and dense lists on the same field as a scalar range, with a
range-only control and indexed SQLite on macOS and Linux ARM64.

The [conjunctive membership comparison](../benchmarks/results/2026-11-23-conjunctive-membership/README.md)
measures intersection of two required lists against the prior planner and
indexed SQLite. Sparse overlap reduced candidate visits and latency.
Full overlap added planning cost without reducing candidate visits.
The [map-reuse follow-up](../benchmarks/results/2026-11-23-membership-map-reuse/README.md)
measures the cost of intersecting the same lists with one map and a reusable
encoding buffer.

The [compound membership bounds study](../benchmarks/results/2026-11-23-compound-membership-bounds/README.md)
measures scalar-bound narrowing with multiple equality prefixes. It also
measures the follow-up that replaces a dense contiguous list with one exact
range per prefix.

The [compound membership gap study](../benchmarks/results/2026-11-23-compound-membership-gaps/README.md)
measures two separate integer runs per prefix against the prior planner
and indexed SQLite. With a wide gap, EMDA reads 136 candidates instead
of 256 and its median query latency falls 43% on both macOS and Linux.

### Transaction cancellation overhead

[`transaction_before_after.py`](../scripts/transaction_before_after.py) alternates separately built binaries for the same two-key transaction workload and verifies every run's recovered counters and samples. It rejects dirty source checkouts and identical binaries; callers must build from the declared revisions in isolated Cargo target directories. The [paired cancellation comparison](TRANSACTION_CANCELLATION_COMPARISON_2026_11_04.md) includes primary and repeat results, VM noise and the limitations of this small in-process workload.

### Concurrent writes and clean restarts

On Linux, [`restart_write_resources.py`](../scripts/restart_write_resources.py) prepares separate, equivalently populated fixtures for the ordinary and checkpoint-backed stores and, optionally, SQLite. Each epoch starts a fresh process, checks every prior workload key plus sampled base and suffix values, then times unique-key durable writes by concurrent workers and verifies the new values. A final fresh process checks every workload key again. Variant order rotates between epochs; the process reports open time, individual write latencies, elapsed write time, RSS and process I/O. The report retains source/binary hashes, fixture identifiers, each sample and VM/cgroup noise telemetry, including partial results on errors.

```sh
cargo build --release --locked --example index_memory_bench --example restart_write_bench
python3 scripts/restart_write_resources.py --directory /path/to/test-filesystem \
  --output /path/to/new-restart-result.json --keys 10000,200000 \
  --key-bytes 128 --tail-keys 1024 --workers 4 --writes 128 --epochs 4
```

The fixture directory must already exist and the output path must be new. The Linux run needs at least two available CPUs. RSS excludes the OS page cache; process I/O includes reads and writes used for verification and metrics. These are clean restarts on warm caches, not simulated crashes or power loss. The diagnostic does not test transactions, total resource bounds, independent machines or competitors other than the optional SQLite path.

To include SQLite, also build `sqlite_restart_write_bench` in release mode and pass `--sqlite-binary target/release/examples/sqlite_restart_write_bench`. SQLite uses WAL and `synchronous=FULL` with one connection per writer; each fetched value has an application-level checksum. The SQLite process records an integrity check separately, outside the open and write timers. SQLite opens lazily while the prototype validates its log on open, so those open timings do not perform equivalent verification. SQLite statement preparation is included in its aggregate write elapsed time. Durability implementations, on-disk formats and memory behavior differ; the comparison does not prove equal power-loss guarantees.

For a separate cache-eviction experiment, add `--evict-fixture-cache`. Before each fresh process, the runner requests Linux `POSIX_FADV_DONTNEED` only for the known files in its own disposable fixture and records those requests. It never drops global caches. This is an advisory hint: dirty pages and lower storage caches may remain, so examine the recorded process `read_bytes` estimates and do not assume a cold device or host. Keep these results separate from warm-cache measurements.

### Collection deletion cursor

[`collection_drop_bench`](../examples/collection_drop_bench.rs) creates a uniquely indexed collection, deletes it in synchronized steps, and verifies recreation after full-log reopen. Build the same example source against the two revisions in isolated Cargo target directories, then run [`collection_drop_compare.py`](../scripts/collection_drop_compare.py) with `--directory`, `--before-binary`, `--after-binary` and a new `--output` path. `--sizes 100,1000,3000 --rounds 4` reproduces the workload settings in the [cursor report](CHECKPOINT_DROP_CURSOR_2026_11_05.md); choose available CPUs and interpret the recorded VM noise and durability formats. The timer excludes setup, marker creation and recovery verification. Log growth includes the marker and deletion steps, but not all files or total disk use.

## Reference deployment R1

[`examples/reference_deployment.rs`](../examples/reference_deployment.rs) runs the [R1 reference deployment](REFERENCE_DEPLOYMENT.md): a managed retained catalog of 1,048,576 keys under a 512 MiB quota, point reads mixed with synchronized eight-key batches, and rotation jobs started at half suffix occupancy. Separate `setup`, `run`, `open` and `verify` processes let `/usr/bin/time -l` measure each phase, and the run and open phases report device bytes. The [2026-11-26 measurements](../benchmarks/results/2026-11-26-reference-deployment-r1/README.md) cover six steady-state trials and six kill drills on macOS APFS with a warm cache. They are reference results, not production measurements.

# KV Competitor Benchmark Harness

Deterministic KV workload runner for comparing:

- **EMDA-DB** via the Python SDK (`sdk/python/emda_db.py`)
- **Redis** (`redis-py`)
- **PostgreSQL** (`psycopg` v3)
- **MongoDB** (`pymongo`)
- **SQLite** (Python stdlib `sqlite3`)

> Use exclusively owned, disposable targets. The runner can delete every key in its assigned namespace. Do not run against shared services. See the [isolated Linux trial](../../../benchmarks/results/2026-12-12-kv-mixed) for measurement limits and instructions.

## Design Principles

1. **Identical deterministic workloads (`workload.py`)**
   - Uses a self-contained `SplitMix64` PRNG and SHA-256 counter-mode binary payloads so every engine receives the exact same sequence of `get`, `insert`, `overwrite`, and `delete` operations across Python versions and hosts.
   - Computes a canonical `digest_sha256` over the full preload + timed operation stream so runs across engines can be verified to have executed the exact same workload.
   - Uses strictly disjoint per-client key partitions (`c{client_id:04d}/k{key_num:08d}`) so `1` and `N` concurrent client runs have an exact, race-free expected value for every `get` and an exact expected final state.

2. **Independent correctness model (`ReferenceModel`)**
   - Replays the generated `WorkloadPlan` independently from empty state, verifying operation preconditions (`insert` on absent key, `overwrite`/`delete` on live key).
   - Verifies every inline `get` response byte-for-byte during the run (outside the timed interval).
   - Performs a post-run full read-back of every expected live key and every deleted key using a fresh connection/verifier, plus a storage reopen + `PRAGMA integrity_check` pass for SQLite.

3. **Explicit transport vs. durability separation (`adapters.py`)**
   - Every JSON result separates `engine_profile.transport` (`kind`, `encrypted`, `connection_mode`) from `engine_profile.durability` (`mode`, `durable_per_write`, `requested`, `observed`).
   - Before timing begins, every adapter queries and verifies the target's actual durability settings and fails loudly (`ConfigurationError`) on any mismatch.

| Engine | Transport Modes | Durability Modes (`durable_per_write`) | Verified Before Run |
| --- | --- | --- | --- |
| `emda` | `tls_session` (TLS 1.3 `X25519MLKEM768` + `TLS_AES_256_GCM_SHA384` + ALPN `emda-session-v1`), `tls_per_request` | `durable` (`true`) | `project_status()`, empty `kv_keys(prefix=...)` |
| `redis` | `tcp`, `tls`, `unix` | `aof_always` (`true`), `aof_everysec` (`false`), `memory_only` (`false`) | `CONFIG GET appendonly`, `appendfsync`, `no-appendfsync-on-rewrite`, `save`; `SCAN` empty prefix |
| `postgres` | `tcp`, `tls`, `unix` | `durable` (`true`), `async_commit` (`false`) | `SHOW fsync`, `synchronous_commit`, `full_page_writes`, `wal_level`; `to_regclass(...) IS NULL` |
| `mongodb` | `tcp`, `tls` | `journaled` (`w=1, j=true`, `true`), `majority_journaled` (`w=majority, j=true`, `true`), `ack_no_journal` (`w=1, j=false`, `false`) | `retryWrites=False`, `retryReads=False`, `WriteConcern`, empty collection check |
| `sqlite` | `embedded` | `wal_full` (`true`), `wal_extra` (`true`), `delete_full` (`true`), `wal_normal` (`false`), `memory_unsafe` (`false`) | `PRAGMA journal_mode`, `PRAGMA synchronous`, `PRAGMA busy_timeout`, empty table check |

4. **No silent retries, no silent skipping**
   - Missing optional drivers (`redis`, `psycopg`, `pymongo`) raise `MissingDependencyError` (CLI exit code `2`).
   - Driver retries are explicitly disabled (`Retry(NoBackoff(), 0)` for Redis, `retryWrites=False, retryReads=False` for MongoDB, no-retry EMDA SDK, single-attempt SQLite/PostgreSQL execution).
   - Any operation failure or correctness mismatch aborts the run immediately with a structured error on stderr and non-zero exit code (`3` for correctness errors, `2` for isolation/config/dependency errors, `1` for execution errors).

5. **Strict disposable target isolation (`isolation.py`)**
   - Requires `--disposable-target` (`disposable=True`) on every run.
   - No default network hosts or ports; endpoints must be passed explicitly.
   - Rejects non-disposable paths/identifiers and refuses pre-existing non-empty fixtures:
     - SQLite: path must contain `kvbench_disposable_` and must not pre-exist.
     - EMDA: project must start with `kvbench-disposable-` or `kvbench_disposable_`, and `key_prefix` must match `^kvbench_disposable_[A-Za-z0-9_-]{1,48}:$`.
     - Redis: `key_prefix` must match `^kvbench_disposable_[A-Za-z0-9_-]{1,48}:$` (never runs `FLUSHDB`/`FLUSHALL`).
     - PostgreSQL: refuses `postgres`/`template0`/`template1`, and `table` must match `^kvbench_disposable_[a-z0-9_]{1,40}$`.
     - MongoDB: refuses `admin`/`local`/`config`/`test`, and both `database` and `collection` must match `^kvbench_disposable_[a-z0-9_]{1,40}$`.
   - Secrets are never passed as raw CLI arguments or written to JSON output; pass environment variable names (`--token-env`, `--password-env`).

## CLI Usage

Inspect a deterministic workload plan offline (no DB connections):

```sh
python3 -m scripts.benchmarks.kv_competitors plan \
  --workload balanced --seed 20261212 --clients 4 \
  --preload-keys-per-client 50 --ops-per-client 200 --value-bytes 128
```

Run a local disposable SQLite benchmark (`1` or `N` clients, repeatable rounds):

```sh
python3 -m scripts.benchmarks.kv_competitors run \
  --engine sqlite \
  --disposable-target \
  --db-dir /tmp/kvbench_disposable_local \
  --durability wal_full \
  --clients 4 \
  --rounds 3 \
  --preload-keys-per-client 50 \
  --ops-per-client 200 \
  --output /tmp/kvbench_disposable_local/sqlite_wal_full_c4.json
```

Examples for explicitly hosted disposable services (for use in a dedicated benchmark environment with optional drivers from `scripts/benchmark-requirements.txt`):

```sh
# Redis (AOF always)
python3 -m scripts.benchmarks.kv_competitors run \
  --engine redis --disposable-target \
  --host 127.0.0.1 --port 16379 \
  --key-prefix kvbench_disposable_run1: \
  --transport tcp --durability aof_always \
  --clients 4 --rounds 3

# PostgreSQL (durable)
python3 -m scripts.benchmarks.kv_competitors run \
  --engine postgres --disposable-target \
  --host 127.0.0.1 --port 15432 \
  --database benchmark --user postgres --password-env EMDA_BENCH_PG_PASSWORD \
  --table kvbench_disposable_run1 \
  --transport tcp --durability durable \
  --clients 4 --rounds 3

# MongoDB (journaled write concern)
python3 -m scripts.benchmarks.kv_competitors run \
  --engine mongodb --disposable-target \
  --host 127.0.0.1 --port 27018 \
  --database kvbench_disposable_db --collection kvbench_disposable_run1 \
  --transport tcp --durability journaled \
  --clients 4 --rounds 3

# EMDA via Python SDK (requires Python 3.15+ / OpenSSL with X25519MLKEM768)
python3.15 -m scripts.benchmarks.kv_competitors run \
  --engine emda --disposable-target \
  --host 127.0.0.1 --port 7443 --server-name localhost \
  --ca-file /path/to/ca.pem \
  --project kvbench-disposable-run1 --credential operator \
  --token-env EMDA_BENCH_TOKEN \
  --key-prefix kvbench_disposable_run1: \
  --transport tls_session --durability durable \
  --clients 4 --rounds 3
```

## JSON Output Structure (`kv_competitors.v1`)

- `schema_version`, `timestamp_utc`, `status`
- `host`: OS, release, machine, CPU count, Python version/implementation
- `harness`: repo version (from `Cargo.toml`), `percentile_method` (`nearest_rank`), `silent_retries_allowed: false`, `silent_skipping_allowed: false`
- `engine_profile`: `engine`, `engine_version`, `driver`, `driver_version`, `transport`, `durability` (requested + server-observed)
- `isolation`: redacted disposable target identifiers and cleanup flag
- `workload`: full `WorkloadSpec`, canonical `digest_sha256`, preload/timed op counts, hit/miss counts, expected final live/deleted key counts
- `summary`: multi-round median/min/max `wall_ops_per_sec`, `median_wall_ms`, median round overall `p50`/`p95`/`p99`/`max`, and pooled `latency_us` across `overall`, `get`, `get_hit`, `get_miss`, `insert`, `overwrite`, and `delete`
- `rounds`: per-round throughput, latency stats, correctness verification counts, adapter telemetry, and cleanup status

## Running Tests (Local SQLite + Offline Contracts Only)

```sh
python3 -m unittest -v scripts/benchmarks/kv_competitors/test_kv_competitors.py
# or with Python 3.15:
python3.15 -m unittest -v scripts/benchmarks/kv_competitors/test_kv_competitors.py
```

### Summarize a six-profile Docker trial

Save one Docker lab JSON per profile (`ordinary.json`, `economy.json`,
`postgres.json`, `redis.json`, `mongodb.json`, `sqlite.json`). From the
repository root, run the following for an existing example.

```sh
python3 -m scripts.benchmarks.kv_competitors.report benchmarks/results/2026-12-12-kv-hot
```

The report matches plans, client image, EMDA hashes and round counts,
requires the lab's durable modes and checks verification counts and OOM
counters. Rates and latencies are medians across timed rounds, including
the median of round maxima in the Max column. Cgroup CPU and block I/O
deltas cover preload, timed work and final checks. Peak memory covers the
container lifetime through sampling, including file cache. SQLite includes
the driver and workload generator. Other rows cover the server only.
Reported device totals sum cgroup device rows. On layered devices check
for double accounting before interpreting them as physical traffic.

Add `--operations` to show median round p50 and p99 by operation plus
the largest single latency across all rounds. GET includes the hit and
miss subsets listed below it. Counts are per round. Categories with no
requests are omitted. Small counts can put the p99 at the maximum.

Apple's system SQLite can leave WAL and shared-memory sidecars on clean
close. Run WAL trials with `--keep-fixture` in an empty, exclusively owned
temporary directory on such systems. Cleanup refuses unexpected sidecars
and leaves the database in place. Do not reuse a previous trial directory.

The Docker driver accepts `--value-bytes` from 1 through 65536 (default 64).
Choose a preload and write count that fit the log and live-key limits.
By default each container, including the driver, gets two CPUs and a 512 MiB
limit without swap. SQLite shares its container with the workload. Server
deployments get two containers, so the limits are per process group and
the total CPU budget differs. Older results may lack a client memory cap.

Use `--equal-total` on **all** six invocations to allocate the same
aggregate CPU and memory ceilings to each deployment including its
driver. SQLite gets one container with four CPUs and 1,024 MiB. Each
server and its driver keep separate two-CPU, 512 MiB limits. Unused
capacity cannot move between those two containers. Network, durability
and client implementation costs still differ. The report rejects mixed
budget modes and comparisons of new records with unmarked older ones.

Add `--include-driver` to the report command to include both process groups.
CPU and block I/O are summed over each group's sampling interval. Memory
shows the larger of the two observed peaks through their sum. These are
bounds on the simultaneous peak over the measured lifetimes. Peaks need
not coincide. The SQLite row stays unchanged. Counters include file cache
and Python's workload model, so they cannot establish database-only RSS.
The report rejects OOM events, decreasing memory peaks and negative CPU
or per-device I/O deltas on either side. It checks each round's elapsed
time against its longest request and its mean latency. Each client runs
one request at a time, so summed request durations cannot exceed the
client count times the round duration, allowing for mean rounding.
These checks detect inconsistent measurements. They cannot reconstruct
raw timestamps from the archived summaries.

### Optional startup and idle resource samples

Append `--resource-samples 5 --idle-seconds 10` to every `docker_lab.py`
invocation for ordinary, economy, PostgreSQL, Redis, MongoDB and SQLite. For
example:

```sh
python3 scripts/benchmarks/kv_competitors/docker_lab.py ordinary \
  --binary "$EMDA_SERVER" --drivers "$drivers" \
  --resource-samples 5 --idle-seconds 10 >ordinary.json
```

Sampling is disabled by default and runs after the normal benchmark container
has been removed. The workload and existing `before`/`after` measurements are
unchanged; `report.py` accepts the additive top-level `startup_idle` record.
Each service repeat uses a fresh server container and the same boundaries:
`process_ready_ns` and `first_query_ns` start immediately before `docker start`.
They end when the TCP probe container exits and when the query container exits after a real driver query
(EMDA `project_status`, Redis `PING`, PostgreSQL `SELECT 1`, MongoDB `ping`),
respectively. The latter includes connection setup and authentication where
configured.

Service reports mark `initial_storage: fresh`. Each EMDA sample gets a new
empty project directory and must initialize its own data log. Storage opens
eagerly by default. Other services use fresh container storage. Older reports
without this marker may reopen EMDA workload data. Keep those startup and
idle results separate from fresh starts. These times include
Docker overhead. The TCP probe polls at 100 ms intervals. Server OOM
events at either idle sample invalidate the trial.
See the [startup and closed-store controls](../../../benchmarks/results/2026-12-13-service-startup/).

Each `idle` record contains the actual `duration_ns`, server cgroup
`cpu.stat` `usage_usec` delta, and `memory.current` at both ends. SQLite instead
has `status: "not_applicable"` and an explicit reason because the embedded
engine has no standalone server process or idle service.

These short loopback samples include client-container and driver startup in
`first_query_ns`; this lab configures PostgreSQL trust authentication and no
Redis or MongoDB authentication. `memory.current` includes file cache and is an
instantaneous cgroup total, not process RSS or peak memory.

### EMDA server runtime for Linux release binaries

By default, `docker_lab.py` and `soak.py` use the pinned Debian server
image (glibc 2.36) from earlier trials. For a public Linux binary that
requires glibc 2.38, pass `--emda-runtime python` to run the server in the
pinned client image (glibc 2.41). The binary still runs directly as
`/server`. This setting leaves client and competitor images unchanged.
Both choices are pinned by digest in `docker_lab.py`.

For example, with a trusted unpacked Linux binary and the isolated
[driver directory](../../../benchmarks/results/2026-12-12-kv-mixed) ready,
run from the repository root on the disposable Docker host.

```sh
python3 scripts/benchmarks/kv_competitors/docker_lab.py ordinary \
  --binary "$EMDA_SERVER" --drivers "$drivers" --emda-runtime python
```

For the mixed service trials below, use the same option on both profiles,
for example `python3 "$script" "$EMDA_SERVER" economy --emda-runtime python`.
Before an EMDA workload, the driver runs `/server --version` in a separate
network-isolated container with the selected image. Failure stops the run
without a fallback. The JSON records `server_runtime`, `server_runtime_image`
(the pinned reference) and `server_version`. Use the same server runtime for
matched ordinary and economy trials. The summary rejects different runtime
names, image digests or version strings. It accepts legacy pairs only when
both rows omit all three runtime fields.

### Large fixtures

The driver regenerates the deterministic initial values during preload and
final verification. It computes expected reads and timed write payloads before
starting the clock. Its memory still grows with the key count, timed operations
and hit values. CPU and I/O measurements across the whole process include
regeneration. Do not compare these totals with an older driver without
accounting for this difference.

For the isolated Docker lab, `--large-fixture` raises the EMDA project
configuration to one million live keys, a 16 MiB ordinary key budget,
a 1 GiB ordinary data log and a
3 GiB economy quota. It sets the barrier timeout to 1200 seconds for every
engine. The ordinary CLI accepts `--preload-timeout-seconds` in the range
1–86400 (default 60). Neither changes request deadlines or retries.
Each container still has two CPUs and 512 MiB without swap. The SQLite
process shares this limit with the driver.

## Mixed service and lifecycle trials

On a disposable Linux host, set `TMPDIR` to a private directory on the
filesystem being tested. The `soak.py`, `maintenance.py`, `fleet.py` and
`interrupt.py` drivers bind the server data directory from that scratch
area. They reject tmpfs and ramfs. Without swap, the server can run out of
memory simply by extending the log on tmpfs. Confirm the mount with
`df -T "$TMPDIR"` and record the backing device and filesystem.
The separate `docker_lab.py` comparison driver stages beneath the checkout.

```sh
export TMPDIR="$(mktemp -d /var/tmp/emda-trial.XXXXXXXX)"
script=scripts/benchmarks/kv_competitors/soak.py
python3 "$script" target/release/emda-server ordinary --memory-mib 512 >ordinary.json
python3 "$script" target/release/emda-server economy >economy.json
rmdir "$TMPDIR"
```

The mixed workload defaults to 64 MiB without swap, six clients and 20
intervals of 15 seconds. The normal deployment unit allows 512 MiB.
Economy uses two glibc arenas. For an ordinary allocator comparison use
`--arenas 2`. These switches affect the server container only. The driver
records memory samples every ten seconds and a final cgroup snapshot.
Failure diagnostics go to stderr. Keep incomplete runs out of rate summaries.

The driver counts exact integer microsecond frequencies separately for
each worker and action, including busy responses. Nearest-rank p50, p99
and maximum retain the previous sorted-sample definitions. Driver memory
now grows with distinct durations in each bucket. Nearly unique durations
can make a dictionary more expensive than a list. The server cgroup
excludes the driver. Use the same driver revision for both arms because
counter updates and final aggregation affect the workload timing.

Each load now records `timeline_ns` using the six workers' common start
barrier. Each pair is [start offset, duration] in monotonic nanoseconds.
The driver keeps one longest call per lane and action (first on an exact
tie) and every admin reclaim interval. Reports contain no keys or values
in these timings. The verifier matches durations against the recorded
maxima and lists calls that overlapped a reclaim in
`maxima_overlapping_reclaim`. Intervals that only touch do not overlap.
These are client observations. They include network time and scheduling,
so overlap alone cannot attribute a slow call to server maintenance.
Earlier runs without timing windows remain comparable in legacy pairs.

For builds with `kv_put_many`, pass `--atomic-probe` to both profiles and
`--require-atomic-probe` to the verifier. Each cycle writes a new revision
of 64 dedicated 1 KiB values in one request, reads it immediately, then
reads it again after economy reclaim (ordinary performs the second read
without reclaim). The six existing workers keep running. The final group
is checked after load and after a clean restart. A refused or uncertain
probe fails the run without a retry. The verifier recomputes all expected
digests. The extra requests are separate from worker CRUD counts and
latency samples, but their CPU, I/O and elapsed time enter the run totals.
A comparison needs matching modes. Legacy reports omit these probes.
The hour-long verifier rejects unknown fields in the report, phase,
result and admission objects. Keep experiment annotations in a separate
file. When adding outcome counters, teach the verifier how to reconcile
them before using the new driver for qualification.

For a server that supports the economy queue controls, compare
`--reclaim-wait-ms 250` with `--reclaim-wait-ms 250 --admission-wait-ms 250`.
The first option sets the storage wait. The second sets a combined SQL and
transaction admission budget of 1–500 ms. Compare busy counts, successful
operations, tail latency and memory together. A longer wait changes the
number of attempts. The driver records the server's `economy_admission`
counters on load when available and requires the configured budget to
match. Older reports without either field remain readable.

For paired endurance runs add `--cycles 120 --interval 30` to both commands
and select `--emda-runtime python` for the 0.9.0 Linux package. Use the
verified binary digest from the extracted package metadata. From the
repository root, with the two output files in the current directory:

```sh
python3 scripts/benchmarks/kv_competitors/verify_soak.py ordinary.json economy.json \
  --binary-sha256 60f1d0c1f1ffc544a6a0d77db87e9e983a7423e8ad91bfd705fba4fcf4f8e9b6
```

The verifier requires at least one scheduled hour, complete operation
counts per client, model agreement across restart, one economy reclaim per
cycle and no OOM events. It checks consistency of supplied reports. Keep
the execution logs and verify binary provenance separately.

Each lane starts with every position present. The verifier checks that
acknowledged deletes minus inserts fit its even or odd partition and
sum to the missing positions for each data type. It also checks that
elapsed time includes the sequential sleeps and reclaim calls. Load
memory sampling starts before seeding and continues through verification.
For hour-long reports allow at most 30 seconds between observations,
including the initial gap and any shortfall against timed load duration.
This allows scheduling delays around a nominal ten-second interval.
A short restart can finish before its first sample.

- `by_kind` reports completed operations per timed second, busy replies
  as a percentage of all attempts, and the highest successful p99 among
  the eight worker/action buckets for that data type.
- `load_cost` uses the server cgroup through the end of verification.
  CPU microseconds per completion include startup, seeding, refusals,
  maintenance and verification. The denominator counts successful timed
  reads and writes. Device write bytes use acknowledged timed mutations
  as the denominator. The separate client and restart are excluded.
- Keep device counters separate. Stacked block devices can report the
  same work at several levels. An empty `io_by_device` means no device
  counters were reported. Buffered writes can still be pending at the
  sample. Compare costs only across matched workloads and environments.

## Economy SQL point reads under a Linux memory limit

From the repository root, pass two independently built Linux executables.
Use a disposable Docker host with cgroup v2, the pinned Python image
from `docker_lab.py` already cached and a private disk-backed `TMPDIR`.
The host needs Python 3.11+ and OpenSSL. The client uses the container's
Python with hybrid TLS support. Run without competing benchmarks.

```sh
python3 -B -m scripts.benchmarks.economy_sql_linux ./base ./candidate --cycles 4 > sql.json
```

Each ABBA trial starts one isolated server with two CPUs, 64 MiB RAM,
zero swap, two malloc arenas and a 32 MiB economy data quota. A separate
client joins its loopback network and reads only the server's `cpu.stat`
counter file through a read-only bind mount. It seeds and verifies 512
rows, then exercises the same one-, two- and three-statement schedules as
`economy_sql_point.py`. Each schedule has 128 warmups and 5,000 measured
reads. The client rotates sessions at the SDK request cap. Mismatched
results, CPU sampling errors, incorrect limits, OOM events or an unclean
exit fail the run. The output contains executable and SDK digests.

CPU milliseconds per 1,000 requests use the change in server user and
system counters around each timed cell. The client is excluded. Elapsed
throughput includes client result checks. Peak memory covers the server
cgroup through the last cell, including file cache. No process RSS or
physical footprint is inferred from this peak. Repeated use of a small
hot table does not qualify large working sets or production concurrency.

## Atomic inserts in Docker

Run one fresh disposable deployment per sample. For example, after
preparing the binary and driver directory as above, run from the repo root

```sh
python3 scripts/benchmarks/kv_competitors/docker_lab.py ordinary \
  --binary "$SERVER" --drivers "$DRIVERS" --equal-total \
  --atomic-width 16 --ops 2048 --preload 0 --value-bytes 64
```

Use ordinary, economy, redis, postgres or sqlite. Standalone MongoDB
cannot commit multiple documents in a single transaction in this lab.
Choose widths 1, 4, 16 or 64. This mode always uses the grouped API
(including width 1), with one client and one round per invocation.
The key count must be divisible by the width, up to 4096 keys of up
to 4096 value bytes each. With 64 keys, both EMDA profiles allow up to
2015 bytes per value with the lab's fixed keys and credentials. Larger
requests exceed the 256 KiB frame after hex encoding. Use width 16 for
4 KiB comparisons across all deployments. All keys are new. The driver submits one
untimed warmup group on distinct keys, then one request per group
using EMDA kv_put_many, Redis MSET or a multi-row SQL upsert in
autocommit mode. There is no client-side accumulation delay.

The separate atomic-insert schema records raw commit duration samples,
elapsed time, keys/s and nearest-rank p50 and p99 per request. Compare
digest_sha256 across engines for matching key count, size and width.
A fresh connection reads every value after the timed loop. SQLite also
reopens its file and runs integrity_check. Servers stay running throughout.
Outer cgroup counters include setup and verification. In atomic mode
`benchmark.write_cpu_us` holds cumulative cgroup v2 `usage_usec` counters
before and after the write loop. Subtract before from after for each role
and divide by timed keys for CPU µs/key. SQLite shares the client process.
For network services the driver reads a read-only bind mount of the
worker's cpu.stat. Samples bracket the timer, include a small sampling
cost and can include background work in the same cgroup. They exclude
connection setup, the warmup call and verification. Keep atomic reports
separate from mixed-workload report.py inputs.

## Separate economy and client memory budgets

On a disposable Linux Docker host with cgroup v2, CPUs 2–5 and the
pinned Python image already cached, run from the repository root.

```sh
cargo build --locked --release --features server,packed-sql --bin emda-server
TMPDIR=/var/tmp python3 -B -m scripts.benchmarks.kv_competitors.isolated_atomic \
    target/release/emda-server --pairs 4 --mib 64 > runs.jsonl
```

The host needs Python 3.11+, OpenSSL, Docker access and permission to
read container cgroup files. Use a disk-backed scratch directory.
The server gets CPUs 2 and 3 and a 64 or 128 MiB memory limit. The
driver and its four independent writers share CPUs 4 and 5 and their
own 128 MiB limit. Both containers disable swap and share only a
loopback network. Each fresh project alternates between foreground
publication and experimental background replay across paired launches.
Each writer submits 800 atomic groups of 16 values (4 KiB each). Each
key has one writer and the first eight bytes identify its revision.

Per-request timing covers the SDK call. Wall time includes batch
construction. After the driver exits, the host samples server counters,
kills the server and checks final values through a fresh container.
The process kill preserves the kernel and cache. This is neither an
immediate cut at acknowledgement nor a physical power-loss drill.
The peak counters include file cache. The end-of-phase anonymous
memory reading does not capture transient peaks. Do not sum separate
peaks as if they occurred together. Preserve stderr and any incomplete
output on failure and check the exit status before using the report.

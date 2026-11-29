# Durable KV against current stable competitors

The baseline used EMDA ordinary storage at `686cf6be` on Raspberry Pi 5
with NVMe ext4. Each client used disjoint 8-byte keys and 64-byte values.
Both the embedded drivers and the Python clients ran on CPUs 0–1. The
loopback Redis server ran on CPUs 2–3. Verification reopened the embedded
store or restarted Redis and checked all inserted keys and values.

The locked Rust build used SQLite 3.54.1 with WAL and `synchronous=FULL`.
The [SQLite amalgamation](https://www.sqlite.org/download.html)
(`sqlite-amalgamation-3540100.zip`, SHA3-256
`92281c86e2957f9b9305890f9ac04204caa7b677cc868dc326d942689df28e30`)
replaced only the C amalgamation and headers in a private vendored
`libsqlite3-sys` copy. The workspace dependency versions were preserved.
[Redis 8.12.0](https://github.com/redis/redis/releases/tag/8.12.0) used AOF
with `appendfsync=always` and redis-py 8.2.0.
[LMDB 1.0.2](https://github.com/LMDB/lmdb/tree/LMDB_1.0.2) used synchronous
data and metadata through py-lmdb 3.0.0 with its 1.0 engine selected. The
runner checked each engine's runtime version.

## Mixed measurements

The first 36 mixed cases verified 240,000 reopened keys. A second matrix
rotated the baseline, a CPU optimization trial and all three competitors.
It completed 180 cases across single requests, mixed reads and writes,
write-only sequences and 1,000-key atomic batches. It verified another
900,300 reopened keys. The mixed workload writes 1,000 keys per client and
checks each value with a read immediately after the durable response.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Read p50 (µs) | Window (s) | CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA baseline | 1.062 / 1.136 / 1.257 | 1.55 | 1.078 | 32.4 | 2.91 |
| 1 | EMDA trial | 1.039 / 1.123 / 1.206 | 1.33 | 1.052 | 26.6 | 2.91 |
| 1 | SQLite | 1.092 / 1.214 / 1.525 | 4.56 | 1.006 | 36.4 | 4.27 |
| 1 | LMDB | 1.003 / 1.048 / 1.731 | 2.54 | 1.024 | 125.2 | 18.17 |
| 1 | Redis | 1.189 / 1.434 / 2.060 | 117.65 | 1.307 | 584.9 | 31.69 |
| 3 | EMDA baseline | 1.975 / 2.216 / 2.331 | 1.46 | 1.779 | 68.7 | 3.70 |
| 3 | EMDA trial | 1.934 / 2.230 / 2.514 | 1.37 | 1.710 | 66.3 | 3.70 |
| 3 | SQLite | 0.476 / 1.190 / 1.290 | 5.89 | 2.207 | 118.2 | 4.95 |
| 3 | LMDB | 3.040 / 5.194 / 6.797 | 4.35 | 3.095 | 256.9 | 18.86 |
| 3 | Redis | 2.088 / 2.564 / 4.179 | 1155.85 | 3.097 | 1042.6 | 33.06 |
| 16 | EMDA baseline | 2.188 / 2.375 / 3.280 | 1.48 | 2.163 | 235.8 | 8.81 |
| 16 | EMDA trial | 2.165 / 2.330 / 2.581 | 1.35 | 2.128 | 211.1 | 8.78 |
| 16 | SQLite | 0.463 / 1.119 / 1.214 | 4.33 | 9.954 | 531.5 | 9.62 |
| 16 | LMDB | 16.428 / 32.974 / 37.136 | 4.17 | 16.661 | 1230.2 | 25.27 |
| 16 | Redis | 2.552 / 3.427 / 6.365 | 2554.98 | 5.319 | 4791.2 | 41.73 |

Latencies pool all samples within a cell. Window time, process CPU and
peak RSS are medians over three runs. Process metrics cover setup and
reopen. Redis's CPU and RSS in the table describe its Python client.
The 16-client Redis server used a median of 0.664 seconds of cgroup CPU
during the measurement window and recorded 27.27 MiB peak process RSS.
The raw results distinguish client and server scopes.

The baseline finished the 16-client mixed window in 2.163 seconds versus
5.319 seconds for Redis and 9.954 seconds for SQLite. SQLite's individual
write p50 was 0.463 ms and EMDA's was 2.188 ms. EMDA remained behind on
four mixed targets. The one-client write p50 was 1.062 ms versus LMDB's
1.003 ms. The one-client window was 1.078 seconds versus SQLite's
1.006 seconds. SQLite also led the three-client write median.

The trial moved single-key pending ranges inline and allocated batch
publication updates only for entries that needed them. Its 16-client
mixed CPU and write p99 fell 10.5% and 21.3%. Its three-client write-only
window increased from 1.799 to 2.048 seconds and its three-client batch
window increased from 5.11 to 5.44 ms. None of the four mixed targets
closed. The trial passed 591 macOS storage tests, eight atomic-batch
integration tests and warnings-denied Clippy. The trial remains in the
archive for comparison.

## Storage diagnostics

Separate, instrumented runs counted 2,024 `fsync` calls for 16,000 EMDA
writes and 16,919 for SQLite at 16 clients. Counts include initialization,
maintenance and reopen. Timed comparison samples ran without tracing.

Disposable file probes measured 1.039 ms p50 for append and full sync,
1.033 ms for append with an xattr update and full sync, and 0.423 ms for
overwriting initialized blocks and syncing data. Adding an xattr update
to the overwrite raised its p50 to 1.013 ms. Reserving an extent without
changing the logical file length left append with metadata at 1.036 ms.

A separate diagnostic placed a checksummed boundary and records in
initialized blocks of the same file. It verified 6,000 records through
clean reopen. Full sync measured **0.449 / 1.079 / 1.141 ms** and data sync
measured **0.446 / 0.459 / 0.465 ms** per record plus boundary update.
A sibling probe checked 15 controlled process interruptions and rejected
five corrupted or truncated fixtures. These probes exercise a
disposable layout and same-boot recovery. The production KV path still
uses its existing witness and synchronization contract.

A third probe kept the boundary in a separate initialized file. It
verified 6,000 reopened records and rejected six log truncations with
the independent boundary left intact. Ordered sequential data syncs
measured **0.851 / 0.875 / 0.893 ms**. Concurrent data syncs, which returned
only after both finished, measured **0.483 / 0.500 / 0.529 ms**. This
compares file operations in a disposable fixture. It does not establish
that an end-to-end KV write fits the same latency or that independent
boundary and log writes are production-qualified.

The next design test is a production-shaped KV prototype that keeps a
checksummed logical boundary separate from reserved physical capacity.
It needs authenticated identity, exact reopen and backup behavior, bounded
capacity growth, checks at interruption boundaries and independent power-loss
qualification before deployment.

## Reproduce

Follow the [version-pinned matrix instructions](../../../docs/BENCHMARKS.md#durable-kv-against-version-pinned-competitors).
The [summary](summary.json) includes all four workloads and resource
metrics. The [raw archive](raw-results.tar.gz) includes both matrices,
probes, syscall counts, setup metadata, test logs and the trial patch.

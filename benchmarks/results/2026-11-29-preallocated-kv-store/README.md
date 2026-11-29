# Fixed-capacity durable KV storage experiment

On Raspberry Pi 5 NVMe and ext4, an experimental EMDA Store completed a
16-client mixed window in 1.029 seconds, down from 2.132 seconds for
the baseline and ahead of Redis at 5.268 seconds. It closed two of the
[four mixed targets](../2026-11-29-current-durable-kv/README.md) in this setup.
SQLite retained the lowest individual write p50 at three and 16 clients.

The suite rotated baseline EMDA, the prototype, SQLite 3.54.1, LMDB 1.0.2
and Redis 8.12.0 across three rounds and 135 cases. It checked the exact
key sequence and value contents for 600,300 entries across reopen or
Redis restart. Each mixed client wrote 1,000 disjoint 8-byte keys with
64-byte values and read each key after its write acknowledged. The
[stable-version report](../2026-11-29-current-durable-kv/README.md)
records durability settings and version provenance.

| Clients | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA baseline | 1.083 / 1.134 / 1.342 | 1.092 | 916 | 0.035 | 2.91 |
| 1 | EMDA prototype | 0.484 / 0.501 / 0.536 | 0.494 | 2,023 | 0.052 | 3.14 |
| 1 | SQLite | 1.099 / 1.243 / 2.040 | 1.035 | 966 | 0.047 | 4.27 |
| 1 | LMDB | 0.986 / 1.005 / 1.678 | 1.007 | 993 | 0.124 | 18.19 |
| 1 | Redis | 1.171 / 1.257 / 1.329 | 1.312 | 762 | 0.560 | 31.69 |
| 3 | EMDA baseline | 1.966 / 2.225 / 2.756 | 1.693 | 1,772 | 0.085 | 3.69 |
| 3 | EMDA prototype | 0.941 / 1.003 / 1.054 | 0.931 | 3,221 | 0.109 | 3.92 |
| 3 | SQLite | 0.474 / 1.179 / 1.255 | 2.210 | 1,358 | 0.098 | 4.95 |
| 3 | LMDB | 3.014 / 5.165 / 7.285 | 3.086 | 972 | 0.271 | 18.86 |
| 3 | Redis | 2.093 / 2.563 / 3.874 | 3.093 | 970 | 1.031 | 33.05 |
| 16 | EMDA baseline | 2.186 / 2.339 / 2.450 | 2.132 | 7,503 | 0.232 | 8.83 |
| 16 | EMDA prototype | 1.027 / 1.157 / 1.456 | 1.029 | 15,551 | 0.260 | 8.97 |
| 16 | SQLite | 0.462 / 1.137 / 1.251 | 10.034 | 1,595 | 0.573 | 9.63 |
| 16 | LMDB | 16.325 / 32.914 / 45.795 | 16.633 | 962 | 1.221 | 24.78 |
| 16 | Redis | 2.551 / 3.402 / 6.153 | 5.268 | 3,037 | 4.826 | 41.23 |

CPU and peak RSS above cover the client process including setup and
reopen. Separately, the Redis server used 0.682 seconds of cgroup CPU
in the 16-client window and reached 27.27 MiB peak RSS. Redis used
loopback TCP with server affinity on CPUs 2–3. Each embedded runner and
the Redis client used CPUs 0–1. Latencies pool the per-request samples.
Wall time, throughput and resource usage use medians across rounds.

At one client the prototype led the write p50 and the window. At three
and 16 clients its write p50 was 1.99× and 2.22× SQLite's. Its 16-client
p99 also trailed SQLite by 0.204 ms. The 16-client mixed result used
12.1% more CPU than baseline EMDA. The isolated one-request window was
lower than baseline at each client count, and the 1,000-key batch window
went from 2.253 to 1.654 ms at one client and from 5.051 to 4.656 ms
at three. With 16 competing batches it moved from 21.747 to 21.807 ms.

## Layout and verification

The prototype uses the existing ordinary Store, group commit
coordinator, record encoding and replay. A private Linux benchmark open
path uses an initialized 8 MiB log and a separate initialized 4 KiB
boundary file. The original commit-state file anchors the log identity.
A write completes only after both file data syncs succeed and the
group's index updates are published. Reopen checks the boundary,
records and the zero-filled region after the witnessed end.

Three controlled process kills preserved all 384 acknowledged keys.
Twelve modified copies failed closed on short log, damaged record,
damaged boundary or unwitnessed tail. An injected data-sync error on
each file independently returned an unknown mutation outcome and
blocked reads and further writes on the affected Store instance.
These are same-boot checks. Physical power-loss behavior, capacity
growth, migration, backup integration and recovery from interrupted
commits require further verification. Reopen currently scans the
preinitialized tail and refuses any data after the witnessed end.

In separate two-file probes, buffered RWF_DSYNC and parallel explicit
data sync measured 0.485 and 0.482 ms p50. Aligned direct I/O raised
p50 from 0.478 to 0.597 ms under RWF_DSYNC, with respective p99 values
of 0.504 and 0.676 ms. Both probes verified 6,000 entries on reopening.
The production Store retains its existing layout and sync behavior.

## Reproduction

Use the runner and version settings in the
[stable-version report](../2026-11-29-current-durable-kv/README.md).
Build baseline at revision `686cf6be439178226b5c70b0392610cac11848e2`.
On a disposable Linux checkout at that revision, apply the archived
`source.patch` and build the same example for the candidate with
`cargo build --release --locked --example durable_kv_write_bench`.
Use the `kv_matrix.py` candidate options with workloads
`mixed,single,batch`, clients `1,3,16`, and three rounds. The
archive also contains the recovery controller, scoped sync-error
injector, file diagnostics, build logs, and exact source hashes.
See [summary.json](summary.json) for all cells and binary digests and
[raw-results.tar.gz](raw-results.tar.gz) for individual samples.

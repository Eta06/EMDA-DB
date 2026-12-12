# ext4 data journaling on the released V3 path

Decision: keep the existing defaults. The per-file journal flag slowed
ordinary 64-byte puts in every pair. Economy throughput gains were small
and reversed in some pairs. There is no consistent improvement.

On Atlas we ran the [published alpha worker](../2026-12-12-09-alpha)
and matching Python SDK on a shared ext4 volume. The test changes only
an individual `records.log` in a fresh disposable project while its server
is stopped. It verifies the V3 header and inode flag before the workload
and again before reopening. No global mount changes, relaxed syncs or
new storage formats. Two CPUs and no swap per worker, 512 MiB ordinary,
64 MiB economy. The hybrid TLS client runs in its own container.

Each pair alternates the order of default and +j across four repetitions.
One client sends 768 distinct puts per size, 64 bytes first and then
4 KiB, using one persistent session per size. The rate divides 768 by
the summed call durations. Each of 16 clean restarts verified the seed
and every value. This covers 24,576 timed writes. The experiment measures
client latency on this host. It does not isolate fsync time, establish
physical durability, or test simultaneous clients.

| Profile | Bytes | Median puts/s default → +j | Median p99 µs default → +j |
| --- | ---: | ---: | ---: |
| Ordinary | 64 | 984 → 881 | 1,751 → 2,260 |
| Ordinary | 4,096 | 867 → 788 | 2,148 → 2,168 |
| Economy | 64 | 897 → 903 | 2,106 → 1,740 |
| Economy | 4,096 | 856 → 888 | 2,379 → 2,034 |

[Raw reports](journal.jsonl) include the server cgroup I/O before
shutdown, which can miss delayed writes and filesystem journal costs.
Use a private disposable ext4 lab with Docker, OpenSSL, lsattr and
permission to set the data journal flag on newly created test files.
Use the [comparison runner](../../../scripts/benchmarks/kv_competitors)
from `ff40ed1b` and the tagged alpha SDK. From the repository root run

```sh
PYTHONPATH=. python3 -B benchmarks/results/2026-12-12-v3-journal/trial.py "$server"
```

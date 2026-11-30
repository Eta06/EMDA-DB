# Next-group readiness during durable KV sync

This analysis reuses the [packed-engine phase trace](../2026-11-30-kv-packed-phase-trace/README.md)
on Pi 5 NVMe ext4. It covers five traced runs per client count
with 1,000 writes per client, or **95,000 traced writes**. Each
client waits for the write and its immediate readback before it
issues the next write.

Requests with the same coordinator timestamp immediately before
wake belong to one group. The analyzer checks that the group
size and reconstructed phase boundaries agree for all members.
It compares each group's call start and queue admission times
with the preceding group's measured completion of both syncs.
The first group of each run has no predecessor.

| Clients | Groups with predecessor | Any request called before previous sync ended | Any request admitted before previous sync ended | Entire next group admitted early | Early admissions / all requests in successor groups |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 5,008 | 13 (0.26%) | 13 (0.26%) | 0 | 20 / 14,995 (0.13%) |
| 16 | 5,057 | 199 (3.94%) | 199 (3.94%) | 0 | 772 / 79,995 (0.97%) |

Positive times below mark events after the preceding group's
sync completed. Percentiles pool groups across the five runs.

| Clients | Earliest next call p50 / p95 / p99 (µs) | Earliest admission p50 / p95 / p99 (µs) | Last admission p50 / p95 / p99 (µs) |
| ---: | ---: | ---: | ---: |
| 3 | 6.17 / 22.82 / 31.17 | 6.98 / 25.26 / 33.83 | 12.65 / 39.63 / 49.89 |
| 16 | 16.48 / 36.48 / 62.87 | 33.70 / 71.35 / 150.81 | 69.83 / 157.22 / 232.26 |

With observed group membership and arrival times, initiating
next-group I/O during the current sync has little opportunity
in this synchronous-client fixture. Splitting a group,
changing wake and admission, or increasing outstanding requests
can change the observed schedule. This analysis does not
measure those alternatives or model a different pipeline's
latency. The tracing build also adds CPU overhead, described
in the original report. No new engine or workload measurements
were taken for this analysis.

The analyzer reads the original trace from standard input:

```sh
tar -xOf benchmarks/results/2026-11-30-kv-packed-phase-trace/raw-results.tar.gz matrix.json \
  | python3 benchmarks/results/2026-11-30-kv-next-group-readiness/report.py
```

[Analyzer](report.py) · [Per-round counts and timing distributions](summary.json)

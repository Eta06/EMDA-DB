# Checkpoint range observations at 50,000 rows

When both exclusive range bounds share a prefix, every key between them
shares it too. The checkpoint transaction retains that prefix in the lower
bound and stores only each observed key's suffix and immutable location.
The writer still validates the full range for missing, changed and new
entries. Open bounds and bounds without a shared prefix still retain full keys.

On the [50,000-row fixture](../2026-11-29-pgrust-analytical/workload.json),
the observed keys took 2,100,000 bytes in the old representation, plus 48
bytes for the bounds. They take 950,048 bytes including both bounds in the
candidate, about 55% fewer. The 2 MiB observation limit and the separate
entry-count limit remain in force. Every baseline checkpoint query hit the
byte limit. Every candidate checkpoint result matched the expected rows.

Each executable ran twice on the same Apple M6 Mac with APFS. Each run used
one warmup and 30 timed executions per query. Values below are pooled
medians in milliseconds.

| Query | Ordinary baseline | Ordinary candidate | Checkpoint candidate |
| --- | ---: | ---: | ---: |
| Scan and aggregates | 5.280 | 5.247 | 6.519 |
| Filtered count and sum | 4.918 | 4.941 | 6.331 |
| Grouped count and sum | 5.895 | 5.903 | 7.170 |
| Joined groups | 10.149 | 10.252 | 11.511 |

Whole-process peak RSS was 37.9 and 35.5 MiB in the two baseline
runs, and 34.7 MiB in both candidate runs. User plus system CPU was
1.18 and 1.23 s for baseline and 2.33 and 2.08 s for the candidate.
The process includes setup and cleanup, and the candidate completed four
checkpoint workloads that the baseline rejected.

The baseline was `29f14196c130d7341b4ddfe5b9bed987a1e92102`. The
[raw results](raw-results.tar.gz) include timing and resource logs,
executable hashes, the measured patch and the focused test log. See the
[machine-readable summary](summary.json) for the exact values.

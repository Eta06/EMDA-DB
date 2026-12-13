# One catalog read per row-filtered SELECT

Compared 1d9c3c11 with the filtered SELECT change in this commit on
macOS arm64. The original executable has the same digest as the earlier
3ef52c48 build. The engine previously loaded the table in the read-set
transaction to check the filter column, then read its catalog bytes
again when planning the query. It cached each new plan even though the
injected filter receives a fresh statement ID on every execution.

The candidate uses the table already checked by this transaction,
builds a private plan and releases it after execution. Parameter checks,
the filter predicate, catalog read-set validation, ordering and
aggregation still apply. No filter values enter the reusable plan cache.
The server already used a private database handle for filtered reads.
An embedded caller can keep a database handle across requests, so it
also benefits from avoiding retained one-use plans.

## Results

Each arm has 24 observations per row across the two binary orders.
The [four-reader method](../README.md) uses 48 warmups and 3,072
timed operations per session. All 3,538,944 timed replies matched,
including 294,912 empty filtered replies and 294,912 table denials.
Mixed uses an unrestricted operator, two filtered readers and one
denied reader. The two and three projection controls are unrestricted.
Reported CPU is server time per attempt, including denials. Read
rates exclude denials. Latency is the highest authorized lane p99
per trial. The table compares medians and counts adjacent CPU wins.

| Profile | Schedule | Reads/s | Server µs/attempt | Worst p99 µs | CPU wins |
|---|---|---:|---:|---:|---:|
| Ordinary | Two | 84,671 → 85,063 | 14.46 → 14.50 | 70.94 → 70.02 | 8/24 |
| Ordinary | Three | 82,189 → 82,120 | 16.55 → 16.56 | 71.79 → 71.85 | 10/24 |
| Ordinary | Mixed | 59,329 → 60,347 | 16.58 → 16.19 | 73.17 → 71.81 | 23/24 |
| Economy | Two | 77,382 → 77,160 | 15.39 → 15.44 | 87.25 → 87.75 | 8/24 |
| Economy | Three | 70,290 → 70,171 | 17.33 → 17.41 | 95.08 → 95.81 | 4/24 |
| Economy | Mixed | 50,569 → 51,645 | 17.72 → 17.31 | 97.52 → 95.98 | 21/24 |

In both orders, mixed CPU fell by at least 2.2% in each profile.
Pooled mixed read rates rose 1.72% on ordinary and 2.13% on economy.
The controls did not show that benefit. Economy three-query control
CPU rose 0.47%, with a 0.77% rise in worst-reader p99.
The data stays hot and small. This does not predict write or scan costs.

For reproduction, use the parent commands with the older binary first
and then reverse the arguments. Place the two files in filtered/ and
set SUCCESS and FILTERED in the parent comparison script to the old
and new hashes for this pair. To verify the recorded data from the
repository root run
`python3 -B benchmarks/results/2026-12-13-sql-scope-load/compare.py`.

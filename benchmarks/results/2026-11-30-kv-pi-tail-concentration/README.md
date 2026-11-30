# Where client write time accumulates in the durable KV fixture

This analysis reuses the raw mixed-workload samples from the
[inline queue comparison](../2026-11-30-kv-pi-inline-queue-matched/README.md)
and the [group-buffer reuse comparison](../2026-11-30-kv-protected-group-reuse/README.md).
Both measured embedded calls on the Pi 5 NVMe filesystem. EMDA
synchronized its independent log and commit boundary. SQLite
3.54.1 used WAL/FULL and a 15-second busy timeout. Each included
case had 1,000 measured durable writes with immediate readback
per client. The original matrices verified every key and value
after reopen.

For each run, the slowest one percent of measured writes were
30 requests at three clients or 160 at sixteen. Their durations
were summed and divided by the summed write durations of every
client in the case. The table reports medians across rounds.
Summations across concurrent clients can exceed elapsed wall time.
They describe where clients spent their measured write time.
They do not identify which part of a request was lock waiting.

| Matrix | Clients | Engine | Write time in slowest 1% | Longest write (ms) | Whole window (ms) |
| --- | ---: | --- | ---: | ---: | ---: |
| Inline queue | 3 | EMDA | 4.30% | 4.36 | 512.95 |
| Inline queue | 3 | SQLite | 57.19% | 1,630.84 | 2,282.46 |
| Inline queue | 16 | EMDA | 3.22% | 4.30 | 616.49 |
| Inline queue | 16 | SQLite | 90.81% | 8,338.38 | 10,249.57 |
| Reuse | 3 | EMDA | 3.29% | 4.23 | 512.47 |
| Reuse | 3 | SQLite | 57.18% | 1,631.03 | 2,214.93 |
| Reuse | 16 | EMDA | 2.27% | 4.18 | 560.92 |
| Reuse | 16 | SQLite | 90.47% | 9,039.41 | 10,237.13 |

At sixteen clients, SQLite's slowest one percent accounted for
about 90% of summed client write time in both matrices. The same
share was 2.27% to 3.22% for EMDA. The original p50 comparison
still favors SQLite at sixteen clients. Whole-window and extreme
request delays favor EMDA in these comparisons. Report both when
evaluating changes to the group commit scheduler.

[Analyzer](report.py) · [Per-round results](summary.json)

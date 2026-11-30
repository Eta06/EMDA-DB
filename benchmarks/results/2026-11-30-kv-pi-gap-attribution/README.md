# Separate the remaining Pi durable write gap by phase

This analysis uses 95,000 request-aligned traces from the
[independent-witness commit path](../2026-11-30-kv-request-phase-trace/README.md).
For a SQLite reference, it takes the median of the p50 values
in 17 uninstrumented rounds per client count. Those rounds come
from the [inline-queue](../2026-11-30-kv-pi-inline-queue-matched/README.md),
[group-buffer](../2026-11-30-kv-protected-group-reuse/README.md),
and [collector-handoff](../2026-11-30-kv-collector-handoff-pi/README.md)
matrices. They used embedded SQLite 3.54.1, WAL/FULL and a
15-second busy timeout on the same Pi NVMe filesystem.

Each counterfactual subtracts the named phase from each request
before recalculating the median. Outside includes the time before
recorded admission and after recorded pre-wake publication.
The sync-only row reports the two-file interval assigned to each
request. The final row calculates the smallest constant reduction
in each request's sync interval that would move EMDA's median
below the reference if all other observed phases stayed fixed.

| Measurement | 3 clients (µs) | 16 clients (µs) |
| --- | ---: | ---: |
| SQLite median of uninstrumented round medians | 476.13 | 461.09 |
| SQLite round-median range | 461.68–555.35 | 459.18–469.50 |
| EMDA measured median, with phase probe | 490.96 | 555.37 |
| EMDA without observed queue time | 483.15 | 530.05 |
| EMDA without observed queue and outside time | 475.65 | 491.67 |
| EMDA sync interval alone | 468.35 | 477.31 |
| Required sync reduction with all other phases fixed | 14.83 | 94.28 |

At sixteen clients the sync interval already exceeds the
reference even if all other measured phases are removed.
Only 9,561 of 80,000 requests had a sync interval under
that reference. At three clients the target is closer to
the measured scheduler and caller overhead.

These calculations preserve the original groups, storage
times and request distributions. Changing the engine may
change all three. The SQLite reference comes from different
rotations, and the EMDA probe changes observed overhead.
Use the counterfactuals to choose what to investigate. The
unaltered, matched comparisons remain the benchmark evidence.

[Analyzer](report.py) · [Source hashes and results](summary.json)

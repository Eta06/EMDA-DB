# Schema-guided SQL scanning

The candidate recognizes compact sorted JSON rows using a layout of
field names and schema rules. It validates each scalar during decoding
and keeps the normal validation path for other stored representations.
The schema comes from the same observed collection metadata as the
ordinary scan path. The candidate does not change range tracking.

On Apple M6 with macOS 27.0 and APFS, the 15,000-row fixture ran three
times per configuration. Each run timed 20 executions per query. The
table shows pooled median latency in milliseconds. SQLite used bundled
SQLite with `synchronous=FULL`, WAL and `fullfsync=ON`.

| Query | EMDA ordinary baseline → candidate | EMDA checkpoint baseline → candidate | SQLite |
| --- | ---: | ---: | ---: |
| `GROUP BY`, 100 groups | 2.977 → 2.435 | 2.948 → 2.418 | 2.253 |
| Filtered SUM | 2.676 → 2.072 | 2.653 → 2.089 | 0.467 |

The neighboring resource run used `/usr/bin/time -l` over the whole EMDA
process, including startup, both store fixtures, the queries and teardown.
Median user plus system CPU was 0.45 s for baseline and 0.44 s for the
candidate. Median peak RSS was 15,450,112 and 11,943,936 bytes respectively.
These three-sample summaries measure whole-process resource use. SQLite's
resource run covered one store, and its raw values are available with that
scope in the archive.

The baseline was `e9c1b75500e16b4db0a1bc5798421ccb74a55d88`. The
[raw 15K results and their reproduction files](15k-and-resources.tar.gz)
include the driver source and exact measured engine patch. The final code
uses an equivalent match guard for the schema check after Clippy review.

## 50,000-row verification of the final code

The [analytical fixture](../2026-11-29-pgrust-analytical/README.md) ran in
baseline, candidate, candidate, baseline order. Each run checked every
result and took 30 samples per query. This run timed the final code.
Checkpoint reached its range-observation limit on the same four queries.

| Ordinary store workload | Baseline median | Final median |
| --- | ---: | ---: |
| Scan and aggregates | 6.64 ms | 5.60 ms |
| Filtered count and sum | 6.45 ms | 5.02 ms |
| Grouped count and sum | 7.32 ms | 5.97 ms |
| Joined groups | 10.22 ms | 10.25 ms |

Whole-process user plus system CPU was 1.29 and 1.30 s for baseline,
and 1.22 and 1.12 s for the candidate. Peak RSS stayed around 37.8 MiB.
The resource scope includes fixture creation, checkpoint verification and
cleanup. See [baseline latencies](50k-baseline.jsonl.gz),
[candidate latencies](50k-candidate.jsonl.gz) and [resource logs](50k-resources.tar.gz).
The candidate executable SHA-256 was
`1a98f1da0112d30894d3de0c58d4d2bb373741b7df76a4bb23325fcae54cb7c6`.

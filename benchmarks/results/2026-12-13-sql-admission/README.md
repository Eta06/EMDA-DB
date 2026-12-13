# Second chances for cached SQL statements

Compared d68e1794 with the changes to the server in this commit.
The baseline inserts each new short query and evicts the oldest when
full. For A, B, C repeated in order, it evicts A just before the next A.
The candidate keeps two reference flags. If both entries were inserted
or looked up since the last reset, a successful miss clears both flags
and skips insertion. The next successful miss can evict an unused entry.
Text retention stays bounded at 512 bytes across at most two statements.
There is one more boolean per cached entry. Authorization and current
catalog checks still run for each request.

## macOS arm64

Each series used six ABBA cycles, fresh stores with 384 rows, 128 warmup
requests and 5,000 timed requests per cell. One Python client used
loopback TLS. Each of the 840,000 timed responses passed type and value
checks. Paths in the reports are shortened. CPU figures are median
server milliseconds per 1,000 requests. CPU wins count adjacent pairs.

| Schedule | CPU | CPU wins | Throughput change | Median p99 change |
|---|---:|---:|---:|---:|
| [One query](point.json) | 10.206 → 10.253 | 6/12 | −0.25% | −0.27% |
| Two alternating | 11.050 → 11.073 | 10/12 | −0.31% | 0.00% |
| Three rotating | 13.236 → 11.657 | 12/12 | +3.86% | −2.86% |
| [Four rotating](switch.json) | 13.271 → 13.334 | 5/12 | −0.21% | +0.40% |
| Change one query every 32 requests | 11.314 → 11.334 | 6/12 | −0.24% | +0.26% |
| Third query every 17 requests | 11.575 → 11.187 | 12/12 | +1.40% | −3.17% |
| New text every timed request | 13.363 → 13.390 | 4/12 | −0.13% | −0.69% |

The last four schedules vary an integer predicate that accepts every
seeded ID. They keep the projection and argument types identical. Warmup
and measurement both start at step zero. The stream overlaps the first
128 texts of warmup, long after eviction. No concurrent-load or cold-read
claim follows. Differences below 1% could reflect noise.

### Reproduce

Build both source revisions with
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
Set BASE and NEW to absolute paths of distinct copies of the binaries.
Use Python 3.15 with hybrid TLS support. Run the second driver in a
temporary directory to leave the standard queries intact.

```sh
set -eu
file=scripts/benchmarks/economy_sql_point.py
lab=$(mktemp -d)
git archive d68e1794 scripts sdk/python | tar xf - -C "$lab"
cp benchmarks/results/2026-12-13-sql-admission/switch.patch "$lab/"
cd "$lab"
python3.15 -B "$file" "$BASE" "$NEW" --cycles 6 --json-out point.json
git apply --unidiff-zero switch.patch
python3.15 -B "$file" "$BASE" "$NEW" --cycles 6 --json-out switch.json
```

## Linux x86-64 under a 64 MiB worker limit

Each process used 512 seeded rows, three schedules, 128 warmup requests
and 5,000 timed requests per schedule. A separate client container shared
the server network namespace. All 1,440,000 timed results matched.
Each worker had a two-CPU quota, no swap and a cgroup peak below 12 MiB.
There were no OOM events.

Changes are ratios of medians across processes. CPU wins compare
server CPU per 1,000 requests in adjacent pairs. Each p99 is measured
per process. Default scheduling and CPU affinity are reported separately.

| Series | Queries | CPU | CPU wins | Requests/s | p99 |
|---|---:|---:|---:|---:|---:|
| [Default](linux.json) | 1 | −1.96% | 5/8 | +0.64% | +5.77% |
| Default | 2 | +4.89% | 4/8 | −3.19% | +4.32% |
| Default | 3 | −12.63% | 6/8 | +3.93% | −1.70% |
| [Pinned ABBA](pinned.json) | 1 | −1.73% | 9/16 | +1.00% | −3.06% |
| Pinned ABBA | 2 | +4.91% | 7/16 | −5.53% | +8.93% |
| Pinned ABBA | 3 | −16.42% | 14/16 | +8.60% | −2.21% |
| [Pinned BAAB](reverse.json) | 1 | −0.88% | 14/24 | +1.08% | −3.34% |
| Pinned BAAB | 2 | −3.26% | 13/24 | +3.73% | +0.06% |
| Pinned BAAB | 3 | −15.99% | 21/24 | +8.25% | −6.00% |
| All pinned | 1 | −1.33% | 23/40 | +1.20% | −4.04% |
| All pinned | 2 | −0.69% | 20/40 | +0.60% | +1.85% |
| All pinned | 3 | −15.94% | 35/40 | +8.11% | −2.70% |

Keep the change for three rotating statements and the occasional third
query. The two-query slowdown in the first two Linux series prompted
the reverse-order run. Its direction changed for CPU and throughput.
The shared host and unequal series lengths limit interpretation. Retain
two-query tail latency as a risk. This small, warm workload does not
qualify concurrent admission or memory pressure.

### Reproduce on Linux

Follow the [Linux setup](../2026-12-13-sql-linux) with d68e1794 as
baseline and the commit containing this report as candidate. Copy
[reverse.sh](reverse.sh) into the scratch directory too. Run
`sh driver.sh`, `sh pinned.sh` and `sh reverse.sh` in that order.
Pinned runs use CPUs 4 and 5 for the worker and 6 for the client.
The reverse report labels the new executable as baseline. Run
`python3 compare.py` here to validate the three reports and normalize
their labels. The script checks binary identities across all series.

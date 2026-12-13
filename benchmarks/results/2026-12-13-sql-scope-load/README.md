# Concurrent SQL reads and tenant visibility

On macOS arm64 the single-reader savings from the
[second-chance policy](../2026-12-13-sql-admission) did not carry over
to four readers rotating three projections. Ordinary consumed more CPU
in 23 of 24 adjacent pairs for that workload. The two binary orders
showed the same direction (+2.02% and +2.53%). Economy also saw a
smaller increase. No tenant visibility or response mismatch occurred.

| Profile | Schedule | Successful reads/s | Server µs/attempt | Worst reader p99 µs | CPU wins |
|---|---|---:|---:|---:|---:|
| Ordinary | Two | 85,016 → 85,234 | 14.51 → 14.47 | 70.33 → 69.79 | 17/24 |
| Ordinary | Three | 83,343 → 82,538 | 16.15 → 16.53 | 71.12 → 71.56 | 1/24 |
| Ordinary | Mixed | 59,694 → 59,437 | 16.45 → 16.58 | 72.79 → 73.25 | 5/24 |
| Economy | Two | 77,377 → 77,263 | 15.49 → 15.44 | 87.35 → 88.44 | 15/24 |
| Economy | Three | 70,793 → 70,269 | 17.32 → 17.42 | 94.67 → 94.60 | 6/24 |
| Economy | Mixed | 50,841 → 50,379 | 17.66 → 17.82 | 96.85 → 97.15 | 4/24 |

Each arrow compares medians over 24 server processes per executable,
78fb219a → 205c65ba. Each series used six ABBA cycles, with executable
arguments reversed for the second series. The comparison groups by
binary SHA-256. CPU wins count adjacent pairs with lower candidate CPU.

Four Python 3.15.2 processes each used a persistent loopback TLS session.
Each server ran ordinary then economy, each with 128 distinct rows.
The first two workloads used four unrestricted readers with staggered
query phases. Mixed used three projections, an operator, two readers
filtered to different tenants and one reader denied access to the table.
Each workload used 48 warmups then 3,072 timed attempts per reader.
Across both series the driver checked 2,949,120 visible rows, 294,912
filtered empty results and 294,912 expected forbidden replies. Any other
error, including busy, aborts the trial. There are no retries.

Rates include verification in wall time and exclude denials from the
numerator. Latencies measure SDK calls. The p99 column uses the highest
nearest-rank p99 among authorized lanes in each trial. Server CPU covers
all four lanes including expected denials, sampled across barriers.
These short hot reads do not qualify a Linux memory limit, writes,
network distance or durable throughput. Request interleaving varies
with scheduling. No cache hit counters were collected.

## Reproduction

Build each revision separately with
`cargo build --locked --release --features server,packed-sql --bin emda-server`.
Set OLD and NEW to the resulting absolute paths. Run from the repository
root on macOS with a hybrid TLS capable Python and OpenSSL.

```sh
python3.15 -B -m scripts.benchmarks.sql_scope_load "$OLD" "$NEW" --requests 3072 --cycles 6 > forward.json
python3.15 -B -m scripts.benchmarks.sql_scope_load "$NEW" "$OLD" --requests 3072 --cycles 6 > reverse.json
```

Run `python3 benchmarks/results/2026-12-13-sql-scope-load/compare.py`
to validate the recorded reports. For fresh builds, copy the comparison
script beside both new reports and set its OLD and NEW digests to those
of the rebuilt binaries. CPU sampling is macOS-only. The short Linux
workflow test checks correctness using the same driver.

## Deferred allocation

Repeated the same experiment comparing 205c65ba with the server change
in this commit. The server now creates an Arc only after deciding to
keep the parsed statement. Duplicate completions and misses that leave
a busy pair intact avoid that allocation. Accepted insertions now allocate
while holding the cache lock. The text budget, two slots and authorization
checks are unchanged.

| Profile | Schedule | Successful reads/s | Server µs/attempt | Worst reader p99 µs | CPU wins |
|---|---|---:|---:|---:|---:|
| Ordinary | Two | 84,607 → 85,087 | 14.46 → 14.46 | 70.31 → 69.75 | 11/24 |
| Ordinary | Three | 82,038 → 82,387 | 16.53 → 16.50 | 71.92 → 71.58 | 15/24 |
| Ordinary | Mixed | 59,295 → 59,488 | 16.60 → 16.56 | 73.65 → 72.92 | 16/24 |
| Economy | Two | 76,870 → 77,177 | 15.49 → 15.46 | 88.58 → 88.67 | 16/24 |
| Economy | Three | 69,917 → 70,344 | 17.47 → 17.34 | 95.06 → 94.94 | 19/24 |
| Economy | Mixed | 50,378 → 50,467 | 17.85 → 17.77 | 97.69 → 97.62 | 20/24 |

All 3,538,944 additional timed outcomes matched. Changes were small.
Three-query economy CPU fell in both orders (0.77% and 0.64%).
Two-query economy p99 rose 0.09% overall. The two-query control
also moved even though steady hits need no insertion. Treat changes
of this scale cautiously. The ordinary three-query regression in the
first experiment remains a risk. Store this second pair of reports
under `deferred/` and set DEFERRED to the third binary digest when
reproducing both comparisons.

## Reuse after successful execution

Compared the deferred allocation server (5af18c05, unchanged in 4bf5022c)
with the server change in this commit. The same four-process macOS
workload ran in both binary orders. The old server marked syntax hits
before authorization. A denied request could keep an entry in the cache.
The new server marks a hit after successful execution and SQL result
conversion on both the general path and the economy reader. This says
nothing about subsequent frame size checks or delivery to the client.

The reference bit belongs to the entry shared by in-flight readers.
An evicted entry can outlive its slot until the last reader drops it,
including its statement text. The open cache still retains at most two
entries with 512 bytes of text in total. Relaxed atomic updates are
eviction hints and convey no access rights. A concurrent reset or
eviction can win a race against a successful read. Each request must
pass authorization even on a hit.

| Profile | Schedule | Reads/s change | CPU change | Worst p99 change | CPU wins |
|---|---|---:|---:|---:|---:|
| Ordinary | Two | −0.79% | +0.24% | +1.39% | 4/24 |
| Ordinary | Three | −0.07% | +0.27% | +0.41% | 10/24 |
| Ordinary | Mixed | −0.27% | +0.18% | +0.74% | 8/24 |
| Economy | Two | +0.29% | −0.60% | −0.61% | 19/24 |
| Economy | Three | −0.32% | −0.01% | −0.02% | 13/24 |
| Economy | Mixed | −0.39% | −0.01% | +0.21% | 14/24 |

All 3,538,944 timed outcomes matched. The purpose of the change is
to keep denied and failed executions out of replacement decisions.
No general performance gain was observed. The regression test
`alternating_sql_reads_recheck_scope_and_bound_retained_text`
reproduced a denied query retaining the second entry before this change.
Both profiles now evict that entry even after a denial and two failed
executions, retaining the successful reader's statement. This test
also checks reuse of successful empty results under row filtering.

Reproduce with the commands above using the deferred allocation build
as OLD and the new build as NEW. Place these reports in `success/`
and set SUCCESS in compare.py to the new executable digest.

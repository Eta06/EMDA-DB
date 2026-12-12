# Key comparisons at checkpoint landmarks

Local macOS arm64 release builds, v0.9.0 vs the checkpoint_view.rs change
in this commit. Each block is authenticated before seeking. Landmark probes
compare just the key. An exact match stops binary search, and the final
lower landmark needs its length to skip inline bytes. The cursor still
checks every entry it returns, including inline CRCs.

| 8 MiB verified cache | Baseline GET/s | Candidate GET/s | Change |
| --- | ---: | ---: | ---: |
| Hot | 1,896,834 | 1,980,366 | +4.4% |
| Wide | 163,430 | 164,263 | +0.5% |

Hot throughput improved in all four cycles. Wide and cache-off differences
were small (cache-off wide −0.4%, hot −0.02%). This measures embedded,
log-backed reads on one Mac. No inference about inline throughput, cold
storage under pressure or end-to-end network latency.

Build each revision using the [summary](cache-read-summary.log) command.
Prepare one fixture with the baseline. For each capacity 8388608 and 0, run
four cycles in baseline, candidate, candidate, baseline order with
`EMDA_BENCH_BLOCK_CACHE_BYTES` set to the capacity and arguments
`economy fixture 500000 cache-read`. Each process checks 20,000 values per
phase including warmup. All 1,920,000 matched, with identical cache counters.
Rates are medians across processes per arm. [8 MiB](cache-read-8mib.jsonl)
and [disabled](cache-read-off.jsonl) include all observations.

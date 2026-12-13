# Linux SQL reuse after authorization and execution

Compared 4bf5022c with 3ef52c48 on Atlas using the
[same four-reader method](../../linux/README.md). The baseline digest
matches the previous Linux candidate. Both builds report 0.9.0.
This isolates the change in when a successful query is counted as
reuse. No experimental adaptive policy or counters were included.

All 4,718,592 timed responses matched across 64 trials. This includes
393,216 filtered empty replies and 393,216 table denials. Maximum server
peak was 10,334,208 bytes within the 64 MiB cap, with no OOM events.
The two projects were measured sequentially per server. Each used 128
rows. These results do not measure memory pressure or large tables.

| Placement | Profile | Schedule | Reads/s change | CPU change | Worst p99 change | CPU wins |
|---|---|---|---:|---:|---:|---:|
| Pinned | Ordinary | Two | −0.24% | +1.04% | −2.10% | 8/16 |
| Pinned | Ordinary | Three | +0.67% | −1.29% | −8.54% | 9/16 |
| Pinned | Ordinary | Mixed | −0.86% | −1.36% | −0.03% | 8/16 |
| Pinned | Economy | Two | −0.24% | −2.73% | −4.73% | 10/16 |
| Pinned | Economy | Three | +1.43% | +2.28% | +0.11% | 6/16 |
| Pinned | Economy | Mixed | −0.07% | −2.58% | −2.26% | 11/16 |
| Default | Ordinary | Two | +0.60% | −0.80% | −4.03% | 7/16 |
| Default | Ordinary | Three | +1.73% | −1.71% | −11.08% | 9/16 |
| Default | Ordinary | Mixed | −1.60% | +1.34% | +1.95% | 6/16 |
| Default | Economy | Two | −0.20% | +0.67% | +1.08% | 9/16 |
| Default | Economy | Three | +7.74% | −7.60% | −25.10% | 13/16 |
| Default | Economy | Mixed | +4.55% | −7.54% | −21.35% | 11/16 |

Each percentage compares medians across both binary orders in one
placement. CPU is server time per attempt. Worst p99 takes the maximum
among authorized lanes per trial. On pinned CPUs mixed economy CPU
fell in both orders (2.79% and 0.27%), while throughput barely changed.
Default placement produced much larger swings. Mixed economy throughput
rose 0.59% in one order and 11.48% in the other. Mixed ordinary throughput
fell in both pooled comparisons. Scheduling and host load vary. This
does not establish that the earlier pinned slowdown relative to FIFO
has been recovered.

Follow the earlier build and run instructions with baseline 4bf5022c
and candidate 3ef52c48. To validate the archived reports from the repo root:

```sh
out=benchmarks/results/2026-12-13-sql-scope-load
python3 -B "$out/linux/compare.py" --reports "$out/success/linux" --hashes \
  f94be21fcf25841e9e319875a40a034c942dbcbf71556d57f8a87fab1273b2e7 \
  f3a074f1e222eef32499f1839db12ff1c6d94bc817f0bd09fba127a338bc0b4c
```

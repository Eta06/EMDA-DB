# Linux row-filtered SELECT planning

The [four-reader workload](../../linux/README.md) compared 1d9c3c11
with its SQL changes from 5b4ad597 on Atlas. The release builds predate
the final test-only assertions in exec.rs. Both report 0.9.0. The
baseline digest matches the previous Linux candidate.

All 4,718,592 timed responses matched in 64 trials, including 393,216
filtered empty results and 393,216 expected table denials. Peak server
memory reached 10,756,096 bytes under a 64 MiB cap without swap. No OOM
events occurred. Each project used 128 rows, with profiles tested in
sequence. This measures hot reads with ample memory.

The mixed schedule uses an operator, two row-filtered readers and one
denied reader. Two and Three are unrestricted projection controls.
Changes compare medians pooled across both binary orders per placement.
Reads exclude denials. CPU per attempt counts them. Worst p99 uses the
slowest authorized reader per trial. CPU wins count adjacent pairs.

| Placement | Profile | Schedule | Reads/s change | CPU change | Worst p99 change | CPU wins |
|---|---|---|---:|---:|---:|---:|
| Pinned | Ordinary | Two | -2.72% | +0.82% | +9.61% | 6/16 |
| Pinned | Ordinary | Three | -3.59% | +3.58% | -0.79% | 7/16 |
| Pinned | Ordinary | Mixed | -2.07% | +2.64% | +6.47% | 6/16 |
| Pinned | Economy | Two | +0.51% | -2.10% | -0.36% | 5/16 |
| Pinned | Economy | Three | -2.45% | -0.97% | +3.52% | 8/16 |
| Pinned | Economy | Mixed | +3.30% | -4.57% | +0.79% | 9/16 |
| Default | Ordinary | Two | +1.12% | -2.98% | +2.10% | 12/16 |
| Default | Ordinary | Three | -0.16% | -1.94% | -0.68% | 10/16 |
| Default | Ordinary | Mixed | +4.58% | -0.23% | -13.60% | 9/16 |
| Default | Economy | Two | -1.33% | +0.38% | -0.86% | 7/16 |
| Default | Economy | Three | -0.34% | +4.42% | +1.22% | 8/16 |
| Default | Economy | Mixed | +2.85% | -5.42% | -12.45% | 11/16 |

Mixed economy CPU fell in each order by 2.33% and 2.56% pinned,
5.16% and 2.87% with default scheduling. Default economy mixed p99
fell 21.37% in one order and rose 6.42% in the other. Ordinary mixed
throughput fell on pinned CPUs overall, alongside a slowdown in both
unrestricted controls. Default placement reversed the mixed result.
The shared host and order sensitivity limit any general speed claim.
This comparison does not resolve earlier differences against FIFO.

Follow the linked build and run procedure with revisions 1d9c3c11
and 5b4ad597. Verify these archived runs from the repository root with

```sh
out=benchmarks/results/2026-12-13-sql-scope-load
python3 -B "$out/linux/compare.py" --reports "$out/filtered/linux" --hashes \
  f3a074f1e222eef32499f1839db12ff1c6d94bc817f0bd09fba127a338bc0b4c \
  bfef2a966f30a327b7ffa1ddb3751950955c1152ea886d0b13dfc3b7d688e30c
```

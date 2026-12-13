# Linux checkpoint read hints with repeated offsets

Atlas x86-64, one million log-backed 64-byte values after reclaim,
two CPUs, no swap, default 8 MiB cache. Every request uses
`get_many_bounded` with 64 slots and a 127 KiB value budget.
See [method and reproduction](METHOD.md). A uses the 06af4abf policy.
B changes advisory read-ahead only. No disk format, integrity checks,
response limits or logical read accounting changed.

## Why narrow the change

The existing Linux heuristic uses the first four sorted positions to
detect scattered reads. With four copies of the first location those
positions span zero bytes. Each copy also consumes a slot in the
24-position advisory window. The first experiment counted distinct
offsets throughout. The second did so if any of the first four
positions repeated. Neither policy was selected.

- [First](initial/) at 64 MiB, 16 draws per batch, continuing throughput
  rose 85.6%. At 64 draws median p99 rose 5.2%, then 10.0% in the
  extended control. The latter increased in six of eight pairs.
- [Second](second/) at 64 MiB, 16 draws, throughput rose 141.2%.
  At 32 draws p99 rose in four of four pairs (median +18.8%) with
  only a 1.7% throughput increase. At 64 draws the extended control
  p99 fell 33.7% even though the hint policy there was essentially
  unchanged. This illustrates host variation. The trials cannot
  attribute a small timing difference to an individual branch.

The final version widens the sample only if the first four sorted
locations all start at the same offset. It looks for four different
offsets spanning over 64 KiB, and counts at most 24 different offsets
per advisory window. The existing minimum of 16 small locations,
100 µs check after at least four slots, and 4 KiB per-hint cap remain.
The four slots can share one actual read. Hints can be ignored by
the kernel. The regular read and checksum paths still decide results.

## Selected policy

Median of per-process measurements, A → B. The first four rows use
four trials per arm. The last two use eight per arm. All columns except
total time are for the continuing pass. Units for p99 are milliseconds
per batch. Read MiB counts physical read bytes, including read-ahead.

| MiB | Draws | Slots/s | p99 ms | Read MiB | Total s |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 64 | 16 | 13,979 → 28,359 | 11.51 → 11.39 | 10.10 → 9.40 | 2.739 → 1.613 |
| 64 | 32 | 15,956 → 14,422 | 14.50 → 16.35 | 21.46 → 22.18 | 2.384 → 2.385 |
| 64 | 64 | 13,606 → 13,646 | 18.89 → 13.85 | 38.34 → 38.33 | 2.601 → 2.486 |
| 256 | 16 | 120,459 → 116,765 | 0.81 → 0.69 | 0 → 0 | 0.820 → 0.826 |
| 64 | 32 extended | 16,943 → 18,288 | 12.20 → 11.30 | 21.47 → 22.90 | 2.209 → 2.014 |
| 64 | 64 extended | 12,372 → 12,781 | 15.52 → 15.49 | 38.30 → 38.30 | 2.818 → 2.627 |

At 64 MiB with 16 draws the change improved continuing throughput and
total time in every pair. Median CPU ticks fell from 19 to 14. End RSS
was 12,440 → 12,366 KiB and anonymous memory 8,776 → 8,768 KiB. File
cache after exit was 54.38 → 54.54 MiB. Both arms reached the 64 MiB
cgroup ceiling without OOM. No meaningful memory win is established.
The 256 MiB control shows a 3.1% lower median rate with no physical
reads. The 32-draw p99 direction reversed on repeat, with higher read
bytes in both series. The extended 64-draw p99 was almost flat. Treat
these controls as noisy. They do not establish a general improvement.

All 1,572,864 returned slots in the final 64 processes matched. The
[overlap](overlap/) directory keeps the original 64 MiB 16- and 32-draw
cells that overlapped Linux lint work. The table uses complete reruns
of those cells. The 64-draw and 256 MiB cells in the original trial log
are the ones retained above. This embedded test excludes TLS, concurrent
writes, inline payloads, and sustained service load.

Production code passed 48 focused Linux unit tests, 10 integration tests
and Clippy. The first 2,200 MiB test build was killed during compilation.
The retry used 4 GiB for compilation and tests, with Clippy rerun after
installing the component and including fuzz fixtures. These build limits
are independent of the benchmark containers.

## Verification

Run in this directory. These are probe hashes, not release artifacts.

```bash
sha256sum -c SHA256SUMS
python3 -B analyze.py 79290331fdc5f5228a9a86548569989062baa926ec84684d687ee4d1b389df4a initial/*.jsonl initial/control/*.jsonl
python3 -B analyze.py 91c4a7e5f72cf23f51d0ec628979d498e62faa482960331f6ccaeee7807e3122 second/*.jsonl second/control/*.jsonl
python3 -B analyze.py c0478d3ecfb453696bef24ed754212b5be7162b486e77aab1afeb5bcb69e9297 *.jsonl control/*.jsonl
```

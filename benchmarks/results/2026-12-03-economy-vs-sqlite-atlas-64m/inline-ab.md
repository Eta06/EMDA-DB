# Inline values (EMDAIDX2, 64 B threshold) A/B — Atlas, 64 MiB cgroup

Bench `8e77f62c`, current main at 2ecf0f80. Order economy, economy-inline,
economy-inline, economy; 1M keys, same fixture and phases each run; fixed
32 KiB index blocks; no global cache flush. Raw output: `inline-ab.log`.

| (two runs each) | economy (off) | economy-inline | change |
|---|---|---|---|
| Base checkpoint after reclaim | 135.0 MB | 199.0 MB | +47% |
| Store on disk at the end | 149.2 MB | 213.2 MB | +43% |
| Reclaim: time / read / written | 5.7–7.0 s / 539–547 MiB / 129 MiB | 7.1–9.1 s / 849–858 MiB / 190 MiB | +1.5x I/O |
| Read p50, cold open | 181–189 µs | 148–170 µs | −10–20% |
| Read p50, evicted / warm | 168–174 µs | 164–176 µs | ~0 |
| Physical read per get (evicted) | 5.9 KiB | 25.4 KiB | 4.3x |
| Write same keys (20k) | 1,198–1,216/s | 1,130–1,179/s | −4% |
| Write distinct keys (100k) | 1,090–1,112/s | 801–869/s | −24% |
| Disk read during distinct writes (folds) | 99 MiB | 2,409–2,412 MiB | 24x |
| Full verify | 442 s | 582–588 s | +32% |
| Read p50 after writes | 293–329 µs | 282–319 µs | ~0 |
| RSS / cgroup peak | 12–18 MiB / 64 | 12–18 MiB / 64 | same |

All runs verified exact; no OOM events.

Verdict: at 64 B with 32 KiB blocks inline values lose. Fewer entries fit in
a block, so the 8 MiB cache covers less of the index, and every fold rewrites
the value bytes. The writer stays opt-in and off. 4 KiB blocks are a separate
measurement still to do.

The read p50 after writes (~300 µs in both arms, against SQLite's 16 µs in
`baseline.log`) does not come from value reads. It comes from per-run lookups,
which a per-run key filter targets.

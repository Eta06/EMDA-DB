# Inline values with 4 KiB reader blocks — Atlas, 64 MiB cgroup

Bench `51bf43c3` (with run key filters), `EMDA_PROBE_CHECKPOINT_BLOCK_BYTES=4096`
in both arms; order economy, economy-inline, economy-inline, economy; same
protocol as `inline-ab.md`. Raw output: `inline-4k-ab.log`.

| (two runs each, 4 KiB) | inline off | inline on | 32 KiB off (`bloom-run.md`) | SQLite |
|---|---|---|---|---|
| Read p50, before writes (evicted) | 157–168 µs | 130–131 µs | 165–167 µs | 119–128 µs |
| Read p50, before writes (cold open) | 151–167 µs | 113–127 µs | 31–32 µs | 5.8–6.1 µs |
| Read p50 after writes (cold open) | 241–266 µs | 260–262 µs | 407–438 µs | 15–16 µs |
| Read p50 after writes (evicted) | 271–279 µs | 329–335 µs | 396–451 µs | 256–259 µs |
| Distinct-key writes | 1,024–1,152/s | 866–899/s | 1,126–1,195/s | 1,989–2,059/s |
| **Full verify** | **362–387 s** | **388–403 s** | **44 s** | 171–180 s |
| Disk at the end | 149 MB | 213 MB | | |

All runs are exact, with no OOM events.

Verdict:

- With 4 KiB blocks, inline values bring point reads before writes to near
  parity with SQLite in the evicted state.
- They do not help reads after writes.
- They cost about 22% of distinct-key write throughput.
- 4 KiB blocks make full verify 8-9x slower than 32 KiB blocks: a streamed
  scan now misses the cache per small block.

Neither setting becomes a default. The 32 KiB default stays. A
scan-specific path, such as read-ahead over consecutive blocks during
verify and scans, is a precondition for any smaller default block.

# Economy with per-run key filters vs SQLite — Atlas, 64 MiB cgroup

Bench `51bf43c3` (45f28f6b plus the kill-test fix). Same protocol as
`baseline.log`: order economy, sqlite, sqlite, economy; 1M keys; prepare
without a limit, then every phase in 64 MiB with no swap. SQLite runs WAL
with synchronous=FULL, embedded. Raw output: `bloom-run.log`.

| (two runs each) | EMDA economy | SQLite | baseline EMDA (no filters) |
|---|---|---|---|
| Read p50, cold open | 31–32 µs | 5.8–6.1 µs | 31–35 µs |
| Read p50, evicted | 165–167 µs | 119–128 µs | 145–179 µs |
| Read p50, warm | 149–172 µs | 76–87 µs | 140 µs |
| Single writer, same keys | 1,166–1,229/s | 2,340–2,484/s | 994–1,228/s |
| Single writer, distinct keys | 1,126–1,195/s | 1,989–2,059/s | |
| **Full verify** | **43.6–44.4 s** | 171–180 s | 77–82 s |
| Read p50 after writes (cold open) | 407–438 µs | 15–16 µs | 325–381 µs |
| Read p50 after writes (evicted) | 396–451 µs | 256–259 µs | 372 µs |
| RSS | 12–18 MiB | 6.4–9.8 MiB | 12–18 MiB |

All verify passes are exact, with no OOM events.

The filters cut full verify by 44% (EMDA is now 3.9x faster than SQLite
here). Point reads after writes did not change. On the Mac without a memory
limit, reads after the same writes stay at 11.5 µs p50, the same as before
the writes, so that gap is not CPU or run lookups. It comes from page cache
and physical I/O inside 64 MiB:

- Opening verifies the whole log prefix (~95 MiB read), which turns over
  the cgroup's cache. SQLite's hot pages survive.
- A get costs two random reads (an index block, then the value in the log)
  where SQLite reads one leaf.

Next: inline values with 4 KiB blocks (`ab4k`), so that one 4 KiB read
holds both the key and the value.

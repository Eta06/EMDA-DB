# Why reads after writes trail SQLite in 64 MiB

Atlas, 1M keys, one fixture per engine: prepare without a limit, then inside
64 MiB 100k distinct writes, a warming read pass and a reopen that reads the
same 20,000 keys three times. EMDA runs current main.

## Layouts (`layout.log`), post-reopen read p50

| Layout | p50 |
|---|---|
| inline values, 4 KiB blocks | 270–294 µs |
| 4 KiB blocks | 290–430 µs |
| inline values, 32 KiB blocks | 324–429 µs |
| SQLite (`direct-ab.md`) | 19–22 µs |

## Per-file reads (`io-split.log`, strace)

In a 32 KiB-block post-write read phase of 60,000 gets, `records.log`
serves 58,871 value reads (one per get). The base index serves 46,108 block
reads (1,342 MiB through the page cache), the delta runs about 9,700, and
the open-time log verification 1,674 64 KiB reads.

strace's per-call times are not a physical-read proxy: SQLite reached
476 µs p50 under strace. The counts and bytes stand.

## Same physical bytes, different distribution (`distribution.log`)

| after reopen | p10 | p25 | p50 | p75 | p90 | mean | disk KiB/get |
|---|---|---|---|---|---|---|---|
| EMDA (32 KiB, 8 MiB block cache) | 45 µs | 255–260 µs | 346–372 µs | 530–535 µs | 627–639 µs | 391–393 µs | 3.8 |
| SQLite | 7 µs | 9–10 µs | 17–18 µs | 144–168 µs | 187–258 µs | 82–107 µs | 4.1 |

More than half of SQLite's gets are served from the page cache. About a
tenth of EMDA's are, and most of the rest wait for one or two reads.

## Verified-block cache size (`block-cache.log`, inline values with 4 KiB blocks)

| block cache | read p50 after reopen | RSS after reads |
|---|---|---|
| 8 MiB (default) | 300–313 µs | 14.7–14.8 MiB |
| 1 MiB | 221–243 µs | 8.2–8.4 MiB |
| 256 KiB | 233–251 µs | 8.2–8.4 MiB |

A smaller in-process cache leaves memory to the page cache, which already
holds the same bytes. In 64 MiB that wins on both speed and RSS.

## Next

Opening reads and hashes the whole base index file through the page cache
(34 MB, or 98 MB with inline values). This happens after the warming pass
and before the measured reads. The opt-in O_DIRECT probe now covers that
read too; its reopen A/B is `index-direct-ab`.

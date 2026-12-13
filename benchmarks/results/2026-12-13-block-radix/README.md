# Narrowing checkpoint directory searches by one byte

At 512 or more blocks, compare the first and last retained separators.
If a byte differs, all separators share the preceding bytes and contain
that byte. A 257-entry cumulative count table maps it to a binary search
interval. The predecessor of the interval remains eligible even when the
interval is empty. Short or unrelated probes use the full search.

The table costs 1,040 bytes on this arm64 build plus allocator overhead
and the index has an optional pointer. Small directories and directories
whose endpoint prefixes have no differing retained byte skip the table.
After measurement, views with an explicit checkpoint read budget were
also excluded to preserve their choice of full-block fallback reads.
The measured benchmark has no such budget. On-disk bytes and validation
are unchanged.

## macOS arm64 embedded GETs

Baseline 3b2decef and the radix change. Medians of eight processes per
arm. Rates exclude opening the store. CPU covers the entire process.

| Values | Block KiB | Directory KiB | Wide GET/s before → after | Hot GET/s before → after | CPU ms before → after |
|---|---:|---:|---:|---:|---:|
| Log | 32 | 209 → 210 | 114,951 → 115,483 | 1,972,573 → 2,112,147 | 436.84 → 431.57 |
| Log | 4 | 781 → 782 | 498,001 → 513,209 | 2,113,079 → 2,209,019 | 170.36 → 164.65 |
| Inline | 32 | 335 → 336 | 98,264 → 98,709 | 4,029,683 → 4,482,106 | 543.33 → 539.31 |
| Inline | 4 | 2,151 → 2,152 | 520,030 → 532,305 | 4,774,358 → 4,954,274 | 218.22 → 214.42 |

The largest hot improvement was 11.23% for inline 32 KiB blocks.
Default log-backed 32 KiB reads improved 7.08% on 64 hot keys and
only 0.46% across a million keys. Peak RSS medians differed by 0–32 KiB.
All 3,840,000 reads passed value checks with matching cache counters.
These warm single-client trials use well-distributed 16-byte keys and
64-byte values whose pattern repeats every 251 keys. The rate test alone
cannot distinguish keys with identical values. The separate block-gap
test uses 18,000 distinct keys as their own values. Skewed leading bytes can put nearly all blocks in one
bucket. Cold device reads, TLS, concurrent loads and tenant density
were not measured.

## Reproduce

Follow the [existing ABBA procedure](../2026-12-13-compact-directory/README.md)
using the revisions above. Copy both measure.py and analyze.py from that
directory into a fresh scratch directory beside the two executables.
To check only this archive, copy analyze.py and this results.jsonl together
into an empty directory and run python3 analyze.py there. The analyzer
resolves its input relative to its own file.

SHA-256 for the measured release examples

```
a9b9dccf1ff7fcfe6b5f6932c8f97897252a11e8a8cf0f4b9fcc45ecfd7467a1  base
e987fad568d0f5e1aaf6bb57be0d5dfac246ad001176424c697940d97b864d0e  new
```

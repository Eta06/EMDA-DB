# Fixed-width checkpoint blocks on macOS arm64

Compare bef1801e with the stride change in this commit. Once every
entry in an authenticated block has the same **encoded** width and at
least two landmark offsets exist, one tagged 16-bit stride replaces
the offsets. A lower-bound search can then probe any entry directly.
Variable widths and blocks with fewer than 33 entries keep their ordinary
landmarks. A single view can contain all of these cases. No disk format,
block size, read budget, cache limit or checksum changed.

## Medians over eight release processes per arm

| Values | Target KiB | Blocks | Directory KiB | Peak RSS KiB | Wide GET/s | Hot GET/s |
|---|---:|---:|---:|---:|---:|---:|
| Log | 32 | 1,039 | 210 → 86 | 11,920 → 11,752 | 114,813 → 115,054 | 2,103,948 → 2,108,343 |
| Log | 4 | 8,334 | 782 → 674 | 12,928 → 12,800 | 520,192 → 520,191 | 2,211,529 → 2,221,955 |
| Inline | 32 | 2,995 | 336 → 216 | 12,160 → 11,864 | 99,805 → 99,852 | 4,517,913 → 4,671,261 |
| Inline | 4 | 24,391 | 2,152 → 2,088 | 14,040 → 14,016 | 536,259 → 535,103 | 4,966,468 → 4,887,960 |

The reason to retain the change is the smaller directory. At the default
32 KiB target, directory allocation fell 59% for log-backed values and
36% for inline values. Peak RSS includes the rest of the process.
Wide throughput changed by at most 0.23%. Hot throughput ranged from
a 1.58% regression on the experimental 4 KiB inline layout to a 3.39%
gain on the 32 KiB inline layout. Wide p99 was unchanged or slightly
lower in all four groups. The data do not establish a general speedup.

Each store held one million 16-byte keys with 64-byte values. The cache
limit was 8 MiB. Each process checked 20,000 warmup, 20,000 repeated
wide and 20,000 hot lookups across 64 hot keys. All 3,840,000 reads
passed the value checks and cache counters matched between arms.
Values repeat every 251 keys. The separate unit test uses unique values
across alternating fixed and mixed blocks, including a final width change,
absent keys and exclusive range bounds. These results do not measure
a typical fraction of eligible blocks, cold device I/O or Linux under
memory pressure. All widths within a block must match to save space.

## Reproduction

Use the [compact directory procedure](../2026-12-13-compact-directory/README.md)
with the two revisions above and its unchanged measure.py and analyze.py.
Run the analyzer beside a copy of results.jsonl. The 4 KiB cells use
the experimental block target, independently of the page grouping option.
Executable SHA-256 digests in baseline and candidate order follow.

```
fe966f4abedb077e80563822c4c2b5048705814ad63d2c6b1d4adc247f5a937f
0180331c783795b5208dda291ba4c1a22073b2dedb1c3aeef863f5d3a175a32d
```

# Synchronized writes on both durable KV files

This follow-up to [direct writes with separate syncs](../2026-11-30-kv-direct-fences/README.md)
compares buffered writes followed by `fdatasync` with `O_DSYNC`
on each of the two descriptors. In every mode, both file operations
complete before the iteration returns. The direct mode combines
`O_DIRECT` with `O_DSYNC` on aligned 4 KiB writes. The small
modes write 1,920 bytes to the data file and 36 to the boundary.
The other modes write 4 KiB per file. [Linux open(2)](https://man7.org/linux/man-pages/man2/open.2.html)

Each host ran five alternating rounds on CPUs 0–1 with ext4.
AtlasServer uses x86-64 virtio storage and Pi 5 uses ARM64 NVMe.
Combined, the 50 cases verified all 24,000 data blocks and 50 final
boundary blocks byte-for-byte on reopen. This file diagnostic
measures syscall behavior and exact clean reopen. CPU and peak RSS
include fixture setup and verification.

The direct synchronized mode improved the Atlas pooled median
from 624.3 to 548.7 µs. On Pi its median rose from 492.1 to
600.1 µs and it lost all five paired rounds. Aligned buffered
synchronized writes improved the Pi median from 492.1 to 481.3 µs.
Small buffered synchronized writes increased Pi p99 from 596.9 to
849.6 µs. The tests do not support changing the engine's sync path.

| Host | Mode | P50 / p95 / p99 (µs) | Window (ms) | Pairs/s | CPU (s) | Peak RSS (MiB) | P50 wins |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| atlas | small-buffered | 627.3 / 1052.7 / 1919.1 | 321.67 | 1,492 | 0.163 | 19.14 | — |
| atlas | aligned-buffered | 624.3 / 927.3 / 1694.3 | 313.51 | 1,531 | 0.163 | 19.15 | — |
| atlas | small-dsync | 571.9 / 875.4 / 1394.5 | 280.79 | 1,709 | 0.148 | 19.25 | 2/5 |
| atlas | aligned-dsync | 595.8 / 891.3 / 1575.6 | 301.25 | 1,593 | 0.153 | 19.24 | 4/5 |
| atlas | direct-dsync | 548.7 / 903.4 / 1519.0 | 281.00 | 1,708 | 0.135 | 19.24 | 4/5 |
| pi | small-buffered | 485.3 / 506.0 / 596.9 | 236.08 | 2,033 | 0.091 | 16.88 | — |
| pi | aligned-buffered | 492.1 / 536.3 / 919.7 | 238.87 | 2,009 | 0.091 | 16.88 | — |
| pi | small-dsync | 488.3 / 612.4 / 849.6 | 235.05 | 2,042 | 0.089 | 16.88 | 2/5 |
| pi | aligned-dsync | 481.3 / 585.8 / 909.5 | 237.96 | 2,017 | 0.089 | 16.88 | 3/5 |
| pi | direct-dsync | 600.1 / 710.7 / 775.2 | 287.47 | 1,670 | 0.080 | 16.34 | 0/5 |

Paired comparisons use the buffered control with the same write
size. [Summary](summary.json) includes host and driver fingerprints.
The [raw archive](raw-results.tar.gz) contains both rotations and
the runner. Run `taskset -c 0,1 python3 run.py matrix fixtures matrix.json`
with an empty scratch fixture parent on the target filesystem.

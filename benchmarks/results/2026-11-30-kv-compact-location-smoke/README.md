# Compact in-memory KV value locations on macOS

The candidate stores the existing bounded value length in 32 bits
and reserves zero internally to represent an absent location. A
zero-length value is stored with an internal length code of one.
The actual location is 16 bytes, down from 24, and its optional
representation is 16 bytes, down from 32. Constructors consume
validated lengths. The on-disk log and checkpoint formats retain
their existing fields and representation.

Two independently built debug executables reported their actual
layout sizes before measurements. The original executable wrote
512,000 keys using the standard Store on macOS. Each executable
reopened the same fixture twice in ABBA order and compared the
full ordered key/value set. The candidate appended 1,000 more
keys and the original executable reopened all 513,000 pairs.
The five opens verified 2,561,000 exact pairs.

| Build | Location / optional bytes | Peak RSS read 1 (MiB) | Peak RSS read 2 (MiB) |
| --- | ---: | ---: | ---: |
| Original | 24 / 32 | 64.16 | 64.17 |
| Compact | 16 / 16 | 54.19 | 54.17 |

Peak process RSS dropped about 15.6% on this diagnostic. These
debug runs are for layout, memory and compatibility. The matched
release measurements on Pi NVMe are still queued. The related
[4.096-million-key batch report](../2026-11-29-kv-batch-scale/README.md)
measured the higher peak that prompted this work.

One initial diagnostic incorrectly reused the first executable
through a shared Cargo target directory. The binary digests were
identical and that run is excluded. The valid run used separate
target directories and asserted both layouts before creating the
fixture. The [summary](summary.json) contains per-run resources.
The [raw archive](raw-results.tar.gz) retains both attempts, the
source patch, the two probe sources and the reproduction script.
Apply the archived source patch to `1ceb991b` for the compact build.

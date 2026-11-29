# Packed SQL reads a witnessed log range outside the writer barrier

The ordinary store captures the log handle, verifies the commit
witness, and records the exact byte boundary while excluding
writers. The handle keeps the generation readable if the live
store switches generations. Prefix hashing and suffix replay run
outside the writer barrier and use only the captured byte range.
Artifact authentication, transaction validation, bounds, and safe
publication still apply.

## Matched Linux comparison

Both locked release servers use `server,packed-sql`. The baseline
is `1c2adefb` and the candidate is `70816fed`. Two
readers query a packed projection as it crosses the refresh limit.
The concurrent workload adds two writers committing 16-row batches
to disjoint key ranges in the projected table. The isolated control
runs only the readers after the threshold update. Each variant
runs six rotations per workload and size on ext4 in a Linux
aarch64 VM using hybrid TLS.

The small log initially holds 443,719 bytes. The large log
initially holds 31,063,426 bytes. Its extra bytes come from 160
seed commits rewriting 48 text values in a separate table before
the projection is prepared. This keeps the projected table at
4,096 rows and changes the canonical prefix size independently.

| Case | Locked log inspection | Captured range inspection |
| --- | ---: | ---: |
| Large log, publication p50 with writers | 691.20 ms | 441.19 ms |
| Large log, publication p50 without writers | 25.40 ms | 25.35 ms |
| Large log, successful write p50 / p95 / p99 | 0.773 / 9.975 / 11.669 ms | 0.743 / 1.444 / 8.960 ms |
| Large log, successful read p95 with writers | 0.778 ms | 0.912 ms |
| Large log, write conflicts | 25 | 6 |
| Large log, read conflicts with writers | 66 | 84 |
| Large log, median CPU with writers | 260 ms | 270 ms |
| Small log, publication p50 with writers | 8.26 ms | 9.47 ms |
| Small log, successful write p50 / p95 / p99 | 0.992 / 1.522 / 5.387 ms | 0.989 / 1.534 / 5.016 ms |
| Small log, successful read p95 with writers | 1.256 ms | 1.176 ms |

The larger fixture reduced successful write p95 by 85.5%,
write p99 by 23.2%, and publication p50 by 36.2%. Read
p95 and conflicts rose in that case. Only one of the six candidate
large-log publications was observed before both writers' final
acknowledgements. File observations include the scheduling delay
and the nominal 3 ms poll interval. The capture transaction still
validates its observations before publication. This comparison
does not isolate each cause of the remaining delay.

## Verification

The 48 fixtures acknowledge 1,536 concurrent write batches
and verify all 196,608 final row values after restarting. The
artifact bytes match across restart. A store regression test
checks that a write can commit during inspection, that new records
are outside the captured range, and that the old transaction
cannot obtain a fresh boundary after the write.
All 15 packed-related library tests passed on macOS and Linux.
macOS also passed the 32 TLS service tests and 15 neighboring
read-set, online handoff, and incomplete-tail tests.

## Reproduction

Build both revisions with independent target directories and
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
Extract the [raw archive](raw-results.tar.gz) and run the probe
from the repository root against the saved executables. Use an
empty directory on a disposable filesystem for the fixtures.

```sh
EMDA_PACKED_PADDING_COMMITS=160 PYTHONPATH=sdk/python:. python3 /path/to/measure.py \
  /path/to/fixtures /path/to/samples.json 6 baseline=/path/to/base captured=/path/to/candidate
python3 /path/to/summarize.py /path/to/samples.json
```

Use zero padding commits for the small-log control.

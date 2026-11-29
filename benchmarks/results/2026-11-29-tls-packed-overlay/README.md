# Batched packed SQL refresh and shared overlay rows

Refresh verifies changed document IDs and reads them in one batch,
using the existing point-reader session and stored document schema
checks. It validates the SQL primary key against the document ID
and keeps the verified integer and boolean values. A linear merge
keeps the signed key order. The next overlay shares unchanged rows
and uses the latest replacement or tombstone per key.

## Matched Linux comparison

The baseline is `37bda178` and the candidate is `020c7035`.
Both use locked release builds with `server,packed-sql`. The probe
repeats the [witnessed snapshot fixture](../2026-11-29-tls-packed-snapshot/README.md)
on ext4 in a Linux aarch64 VM. Each cell runs six rotations.
The two readers and optional two writers use hybrid TLS. Writers
commit 16-row batches to disjoint ranges in the 4,096-row projected
table. Log sizes are 443,719 and 31,063,426 bytes before the window.

| Measure with two writers | Prior refresh | Batched refresh |
| --- | ---: | ---: |
| Large log, successful read p50 / p95 / p99 | 0.682 / 1.573 / 1.944 ms | 0.666 / 1.371 / 1.685 ms |
| Large log, successful write p50 / p95 / p99 | 0.886 / 1.563 / 7.622 ms | 0.872 / 1.447 / 7.637 ms |
| Large log, publication p50 | 32.34 ms | 31.87 ms |
| Large log, read / write conflicts | 24 / 12 | 20 / 10 |
| Large log, median server CPU | 175 ms | 170 ms |
| Large log, median peak server RSS | 19.78 MiB | 21.59 MiB |
| Small log, successful read p50 / p95 / p99 | 0.722 / 1.618 / 1.988 ms | 0.701 / 1.547 / 1.901 ms |
| Small log, successful write p50 / p95 / p99 | 1.072 / 2.009 / 8.288 ms | 1.069 / 1.700 / 5.603 ms |

Large-log read p95 and p99 fell 12.8% and 13.3%. Its write p99
was similar and median peak RSS rose by 1.81 MiB. Both builds
showed the new artifact before both writers' final acknowledgements
in all six concurrent runs at each log size. The VM measurement
covers a virtual disk and observed file publication. It leaves
physical power-loss qualification and broader loads open.

The test suite checks overlay insertion, replacement, deletion,
signed ordering, reuse of unchanged row allocations, CRC rejection and authenticated
attachment. All 1,536 concurrent write batches were acknowledged
across the 48 fixtures. All 196,608 final row values matched after
process restart, and the published artifact bytes were preserved.
All 17 packed-related library tests passed on macOS and Linux.
The 32 macOS TLS service tests also passed.

## Reproduction

Build the two revisions independently with
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
The [raw archive](raw-results.tar.gz) includes both sets of samples,
the runner, and summary output. Run from the
repository root with an empty fixture directory.

```sh
EMDA_PACKED_PADDING_COMMITS=160 PYTHONPATH=sdk/python:. python3 /path/to/measure.py \
  /path/to/fixtures /path/to/samples.json 6 baseline=/path/to/base overlay=/path/to/candidate
python3 /path/to/summarize.py /path/to/samples.json
```

Use zero padding commits for the small-log control.

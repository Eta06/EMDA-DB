# Packed SQL rollover from a witnessed snapshot

Maintenance builds the artifact from a bounded, read-only snapshot
paired with the witnessed log boundary at capture. The snapshot
can be published after additional writes commit. Attachment
authenticates the artifact, compares the log prefix, validates
the bounded tail and reads the changed rows from the transaction's
view. A schema change in the tail invalidates attachment.
Regular SQL transactions still validate their observations.

## Matched Linux comparison

Both release servers use the same Cargo lock and
`server,packed-sql` features. The baseline is `cef5fdb3` and
the candidate is `73141333`. The fixture repeats the
[witnessed-range comparison](../2026-11-29-tls-packed-witness-boundary/README.md)
on ext4 in a Linux aarch64 VM. It checks two readers alone and
two readers with two writers making 16-row updates to the
projected table. The 443,719-byte and 31,063,426-byte logs
keep the same 4,096 projected rows. Each cell runs six rotations.

| Measure | Capture with read-set validation | Snapshot capture |
| --- | ---: | ---: |
| Large log, publication p50 with writers | 457.17 ms | 31.00 ms |
| Large log, publication range with writers | 71.16–485.94 ms | 28.65–32.77 ms |
| Large log, publication p50 without writers | 25.78 ms | 25.93 ms |
| Large log, successful write p50 / p95 / p99 | 0.726 / 1.556 / 6.051 ms | 0.883 / 1.466 / 6.348 ms |
| Large log, successful read p95 with writers | 0.903 ms | 1.421 ms |
| Large log, successful read p95 in first 100 ms with writers | 0.794 ms | 0.735 ms |
| Large log, read / write conflicts with writers | 65 / 8 | 22 / 11 |
| Large log, median CPU with writers | 275 ms | 170 ms |
| Large log, median peak RSS with writers | 19.48 MiB | 20.44 MiB |
| Small log, publication p50 with writers | 8.28 ms | 8.69 ms |
| Small log, successful write p50 / p95 / p99 | 1.048 / 2.005 / 5.770 ms | 1.066 / 1.768 / 4.677 ms |

In the large-log case the candidate artifact first appeared
before both writers' last acknowledgements in all six rounds.
The baseline did so in one. The median fell 93.2%, while
full-window read p95, write p99, and peak RSS increased. The
file observation timestamps publication at the path. In-memory
attachment can complete later. The run uses a virtual disk and
covers process restart. Physical power-loss qualification remains
open.

## Verification

All 1,536 concurrent write batches were acknowledged across
48 fixtures. After restart all 196,608 final row values
matched the independent oracle and the artifact bytes were
preserved. A unit test also builds an artifact after a later
update, delete and insert, verifies that attachment applies
all three, and checks that a subsequent DDL change refuses
the original artifact.
All 16 packed-related library tests passed on macOS and Linux.
The 32 TLS service tests also passed on macOS.

## Reproduction

Build both revisions in independent target directories using
`cargo build --release --locked --features server,packed-sql --bin emda-server`.
Extract the [raw archive](raw-results.tar.gz) and run from the
repository root with an empty fixture directory.

```sh
EMDA_PACKED_PADDING_COMMITS=160 PYTHONPATH=sdk/python:. python3 /path/to/measure.py \
  /path/to/fixtures /path/to/samples.json 6 baseline=/path/to/base snapshot=/path/to/candidate
python3 /path/to/summarize.py /path/to/samples.json
```

Set the padding count to zero to reproduce the small-log matrix.

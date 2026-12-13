# Concurrent point reads and writes during checkpoint bulk reads

## Linux results

Releasing the state guard before log I/O reduced writer p99 and single
GET p99 in all eight paired comparisons at 64 MiB. We retained the change
for the shorter waits and lower elapsed time under contention. There is
a cost at 64 MiB. Median single GET latency rose by 11.5% and 5.3%
respectively and median bulk latency rose by 3.8% and 3.1%.

Each cell shows A → B, medians of four per-process measurements per arm.
All latency columns are milliseconds per call. Wall time excludes open.

| MiB | Batch | PUT p99 | GET p99 | Bulk p99 | Wall seconds | Open + wall seconds |
|---:|---:|---:|---:|---:|---:|---:|
| 64 | 64 | 10.527 → 6.760 | 5.655 → 2.625 | 7.917 → 7.964 | 1.604 → 1.261 | 2.076 → 1.706 |
| 64 | 256 | 20.187 → 13.384 | 16.056 → 8.768 | 19.395 → 20.134 | 0.965 → 0.911 | 1.393 → 1.287 |
| 256 | 64 | 4.029 → 4.030 | 0.092 → 0.086 | 2.916 → 2.800 | 0.761 → 0.725 | 1.114 → 1.062 |

At 256 MiB the timed phase recorded zero median physical read bytes
and essentially unchanged PUT p99. Median peak process RSS differed
by less than 0.1 MiB in every cell. All 393,216 bulk results, 36,864
single reads and 4,608 writes checked on reopen matched. No OOM events.
This tests embedded calls on one shared Linux host. It does not measure
TLS, server admission, sustained saturation or crash recovery.

Verify the [samples](report.jsonl.gz) from this directory. The uncompressed
SHA-256 is `ca7614831e20954aa62e6cb58e230c96a9d36b7034c8c5d2d0dfe24fb740c767`.

```sh
python3 -B analyze.py report.jsonl.gz 0420168916075ab3107f80bce85284f93baf2ba49e94d0379b2ccd555809596b
```

## What the experiment isolates

Both arms use the same release executable built from 1ef6776d plus
[the measurement patch](measure.patch.gz). A holds the state read guard
until the bulk log reads finish. B releases it after resolving the full
batch, including overlay entries, tombstones, inline values and size
admission. Both use the same captured log handle, CRC checks and bounded
Linux read hints. The extra Arc reference is common to both arms.
This isolates lock duration. The product has no environment switch.

The append-only log keeps committed value offsets valid across later
writes. Replacing the log requires ownership of the store. Checkpoint
rollover and fold can change the index while these reads are underway,
so they must never re-resolve keys from the replacement. A separate
unit test pauses a real bulk read inside the log adapter, completes
mutations and rollover, then checks the original result. It also checks
that the direct read permit stays occupied during the pause.

## Method

Each process gets a private copy of the same reclaimed one-million-key
fixture with 16-byte keys and 64-byte values containing the key ordinal.
The host driver evicts only the copied files and checks large-file
residency before launch. Each Linux container has two CPUs, the indicated
memory limit, no swap and no network. Three threads meet at a barrier
before every round.

- One reader calls get_many once with a seeded random batch and verifies
  every result in order.
- A second reader issues eight independent seeded single-key gets and
  verifies each value.
- A writer waits 500 µs after the barrier, then inserts one disjoint key.
  Timing excludes that delay. The probe closes and reopens the store
  and verifies every acknowledged write.

The barrier aligns starts without guaranteeing which thread runs first.
This closed-loop workload measures overlapping requests, not a fixed
arrival rate. Each process reads 16,384 keys in bulk. Changing batch
size changes the number of rounds, single gets and writes. Compare
only within a given size and memory limit. No retries or discarded
warmups. Wall time includes barriers and verification but excludes open
and post-run reopen. The timing samples are in nanoseconds. The analyzer
takes nearest-rank percentiles per process and then medians across four
processes per arm in two ABBA cycles. With 256 keys per call there are
only 64 writes per process and p99 equals the maximum. Host activity and
scheduling can affect tail measurements.

## Reproduction

On a Linux host with the pinned images cached and Docker bind mounts
owned by the caller, use a private disposable directory. Build containers
download locked dependencies. From the repository root run

```bash
set -eu
lab=$(mktemp -d /var/tmp/emda-mixed.XXXXXXXX)
r=benchmarks/results/2026-12-13-bulk-concurrency
git archive 1ef6776d Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$lab"
cp "$r"/{build.sh,run.py,analyze.py,measure.patch.gz} "$lab/"
cp benchmarks/results/2026-12-13-page-groups/pages.py "$lab/"
cp benchmarks/results/2026-12-13-unique-stream/unique.patch "$lab/"
cd "$lab"
git apply --unidiff-zero unique.patch
sh build.sh prepare
git apply -R --unidiff-zero unique.patch
gzip -dc measure.patch.gz | git apply -
sh build.sh mixed
python3 -B run.py --prepare
python3 -B run.py > report.jsonl
python3 -B analyze.py report.jsonl "$(sha256sum mixed | cut -d' ' -f1)"
```

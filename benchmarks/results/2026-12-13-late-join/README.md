# Can writers join during writeback?

**Keep the existing write path.** The file test gives a second group
a predictable arrival, but real TLS writers spread out. At 200 µs,
near the file test's median check time, only 17.3–29.5% of steady
four-client drains had two more writes queued. At least one write
arrived in 48.8–75.1%. With departing clients these fractions fell to
1.8% and 11.0%. A single writer never had another arrival.

The clocks start at different events (queue drain versus file append).
A second drain would itself change future arrivals. These fractions
cannot predict a speedup. The first completion penalty, variation by
trial and [earlier tail regressions](../2026-12-13-tls-gather/) argue
against adding a writeback wait to every commit. Single-join cases
could still help. An engine trial would need its own mixed-load p99,
sync error injection and crash recovery tests before adoption.

## File experiment

[48 trials](table.md) on Atlas x86-64, Linux 6.12.118, ext4 on
`/dev/vda4`. Each trial starts with an empty temporary file, a 28-byte
header and a 36-byte synthetic marker. Each group is 220 bytes, shaped
like two small records. Both arms replace the xattr and issue full fsync
for every committed group or combined pair. Control commits groups
separately. Early waits for the first append's data writeback with
`sync_file_range` before checking once whether a second group could join.
If ready, the second group appends before the marker and shares the
sync. Otherwise it gets its own commit. Solo has no second group.

At a fixed 150 µs arrival lag, the median trial joined 98.3% of pairs.
Mean time to finish both fell from 1,848 to 1,121 µs, winning all
six adjacent pairs. First completion p50 rose from 887 to 1,069 µs.
Without a second group the early arm won three of six mean comparisons.
The [earlier smaller append](../2026-12-13-tls-no-wait/phases.md)
also showed a first-completion penalty.

Synthetic arrival time is relative to first append start. A single
thread models availability and spins only if first sync finishes before
arrival. No client or queue is involved. The raw rows contain elapsed
nanoseconds to the check, first completion, last completion and a 0/1
join flag. Each table cell shows a median of six trial statistics in
three ABBA cycles per lag. Each fresh file had 32 warmups and 512
measured iterations. File bytes and final xattr matched on reopen.
This measures a filesystem cost and cannot establish crash safety.

## TLS arrival experiment

The [instrumentation](instrument.py) tracks time from draining the
ordinary queue to another enqueue before publication completes. Each
[table](arrivals.md) entry reports the fraction of all drains with
at least one / at least two such arrivals by each elapsed time. The
queue cap exceeds the number of clients, so there is no backlog left
at the drain. The default collection delay before draining is unchanged.
No second drain, writeback call or new delay is installed. The driver
uses only its control arm. Clock reads and counters add overhead.

Each client process mixes 40% GETs with 20% each inserts, overwrites
and deletes, using 64-byte values. The ordinary server has two CPUs
of quota and 512 MiB with no swap. Restart verification compares every
final live and absent key. The single client checks the counters when
no concurrent writes are possible. Economy uses a separate coordinator
and is outside this queue measurement.

All six trials verified 8,400 reads during load and 5,544 live plus
4,200 absent keys after clean restart. The counters tracked all 12,600
writes. No server cgroup OOM was reported. The steady four-client
trials used 3,600 sync groups for 7,200 writes. The other patterns
each have just one trial. These are development measurements.

An initial driver attempt expected a write counter on the read-only
restart and stopped without producing a trial. The corrected driver
requires zero such records on restart and one on each writing phase.
The [binary and instrumented source digests](binary.sha) matched
before retrying. The driver digest is for the corrected version.

## Reproduction

Run from the repository root on Linux with Docker and the pinned images
cached. Cargo needs dependency access. Use a fresh directory on ext4.

```sh
set -eu
base=benchmarks/results/2026-12-13
r=$base-late-join
lab=$(mktemp -d /var/tmp/emda-late.XXXXXXXX)
git archive 97bfb5a1 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python scripts/tests/fixtures | tar xf - -C "$lab"
cp "$base-tls-no-wait/phase.py" "$base-tls-gather/mixed/gather_mixed.py" "$r/probe.py" "$r/instrument.py" "$r/measure.sh" "$lab/"
(cd "$lab"; python3 -B probe.py > trials.jsonl; gzip -n trials.jsonl; sh measure.sh)
```

To verify the archived run offline from this directory with Python 3.10+:

```sh
sha256sum -c SHA256SUMS
python3 -B review.py | diff -u table.md -
python3 -B arrivals.py | diff -u arrivals.md -
```

# More frequent economy delta publication under 64 MiB

Keep the current publication threshold. Publishing smaller deltas cut the
worst request in every pair but raised p99 in 22 of 24 pairs. Reducing
the bytes per publication alone shifts delay onto more requests. No new
server setting or format change follows from these measurements.

All 48 trials passed after a clean restart with 1,310,720 exact values
from 81,920 timed batches plus the warmup checks. No cgroup OOM,
worker error or refused write was reported.

| Target | Batches | Pairs | Max ms A → B | p99 ms A → B | p99.9 ms A → B | Keys/s A → B |
|---|---:|---:|---:|---:|---:|---:|
| 16 MiB | 1,024 | 8 | 141.26 → 33.07 | 2.84 → 3.48 | 4.44 → 30.17 | 8,185 → 8,282 |
| 16 MiB | 3,072 | 4 | 155.02 → 33.75 | 4.00 → 4.68 | 8.33 → 32.23 | 7,312 → 6,749 |
| 8 MiB | 1,024 | 8 | 139.69 → 22.55 | 2.93 → 4.78 | 4.41 → 20.44 | 8,532 → 7,827 |
| 8 MiB | 3,072 | 4 | 152.02 → 22.99 | 3.79 → 5.32 | 7.48 → 20.71 | 7,499 → 7,342 |

Medians of per-process metrics. Compare each B with its own A.
Nearest-rank p99.9 is only the second or fourth slowest request here.
The 64 MiB baseline publishes every 1,016 batches after the first full
suffix, 16 MiB every 254 and 8 MiB every 127. This moves publication
into p99.9. Excluding the union of both arms' publication positions,
median paired p99 changes were +10.06%, +0.36%, +11.28% and +5.09%
in table order. These remaining calls can still overlap merges.

At 3,072 batches, 8 MiB reduced median peak server RSS from 11.99 to
9.89 MiB and median server CPU time on triggering requests from 389 to
317 ms in total. The median number of merges rose from one to ten.
The median total client time in those requests rose from 417 to 446 ms.
No trial reached a base fold. The 16 MiB arm had five median merges
at this length and spent 370 ms in publication requests versus 431 ms.

The probe does not qualify tighter quotas, overwrites, grouped single
puts, other record sizes, concurrency, abrupt shutdown or full-chain
pressure. For a lower maximum without more synchronous publications,
investigate moving verified work outside the writer gate. Any such
prototype must revalidate its inputs before installation, preserve
corruption detection and account for pinned memory and disk space.

## What the trial changes

One Linux release build from eb280830 with a disposable probe in the
checkpoint commit path. A retains the 64 MiB suffix limit. B requests
publication before a batch would take a nonempty suffix above 16 MiB or 8 MiB in separate comparisons.
Both use the same worker, quota admission, reclaim reserve, CRC and
digest verification, sync policy and disk format. The probe selects a
target once per process and prints the number of bytes published after
each successful publication. It does not change the hard recovery limit.

Each fresh economy project has a 1 GiB quota and a single persistent
Python TLS client. Server and client share two pinned CPUs, 64 MiB and
no swap. The client inserts a warmup value, then groups of 16 distinct
ordered keys with 4 KiB values drawn from a repeating pool of 256. Each
DB02 group occupies 66,042 bytes. The first suffix includes the 30-byte
warmup. The driver requires exactly the expected lengths in order.
The trigger positions are calculated from those record sizes. Only the
triggering request includes synchronous publication. Background maintenance
may overlap other requests. A clean shutdown precedes a new process,
a check of the warmup key and a byte comparison of every inserted value.

The 16 MiB schedule uses AB BA BA AB and the 8 MiB schedule reverses it. Rates include the TLS
loop and client code. CPU and peak RSS are for the server process.
The CPU interval ends after the last timed response. Peak RSS includes
startup. Linux process write_bytes is cumulative up to that response,
including preparation and excluding any subsequent shutdown work. Disk
size sums logical file sizes in the project scratch tree after shutdown.
Reopen includes launch, TLS and the first authenticated read. Verification
time covers the remaining sequential grouped reads. All times are wall
clock except explicit CPU measurements. The host was shared.

## Reproduce

From the repository root with the pinned Docker images available on
Linux, use a disk-backed work directory, cgroup v2 and CPUs 2 and 3.

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-publication-target"
work=$(mktemp -d /var/tmp/emda-target.XXXXXXXX)
git archive eb280830 Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e/../2026-12-14-delta-publish/build.sh" "$e/sixteen/replay.py" "$e/"*.py "$e/"*.sh "$work/"
cd "$work"
gzip -dc "$e/probe.patch.gz" | git apply -
sh build.sh
bash driver.sh "$work"
sh next.sh
python3 -B review.py
```

For offline review, run `python3 -B review.py` in this directory.

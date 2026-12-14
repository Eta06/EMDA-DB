# Concurrent reads while staging economy delta files

The three-key TLS read deliberately issued at the start of staging fell
from 12.07 ms to 0.59 ms by median. All 12 paired trials improved.
The ranges were 9.55–14.96 ms and 0.47–1.41 ms. The earlier replay
experiment used a different collision point. Do not add the gains.

| Metric | A median | B median | Median paired change | B lower |
|---|---:|---:|---:|---:|
| Concurrent read ms | 12.074 | 0.591 | −94.99% | 12/12 |
| Read start after write start ms | 137.87 | 129.10 | −1.59% | 6/12 |
| Triggering write ms | 152.84 | 141.10 | −0.77% | 6/12 |
| Triggering request server CPU ms | 134.88 | 132.60 | +1.36% | 5/12 |
| Write p99 ms | 3.26 | 3.10 | −2.39% | 7/12 |
| Loop keys/s | 7,674 | 8,152 | +2.18% | 5/12 |
| Peak server RSS MiB | 11.64 | 11.68 | −0.15% | 6/12 |

Changes are medians of 100 × (B/A − 1) over matched launches.
Column medians are independent. Loop rate includes reader setup and
validation. The write rate improved in just five pairs. No consistent
write gain was established.

All 24 reads completed before the triggering write ACK and saw the
previous committed values without the new key. All post-ACK checks
passed. Clean restarts verified 393,216 grouped values plus the warmup
keys. No OOM or worker failure was reported.

## Scope

One instrumented x86-64 release executable on Atlas, with the same
[paired TLS driver](../2026-12-14-replay-readers/) and 64 MiB memory cap.
Both arms already allow readers during log replay. Here the driver's
`REPLAY` marker fires **after** replay, at the start of delta file
staging. Dispatch time is relative to the triggering write.

* A holds exclusive view state during staging and copies each key into
  a box. This models the previous behavior with the generic encoder.
* B releases exclusive view state during staging, borrows the overlay
  keys, then reacquires state and checks health before publication.
  Directory entries still own their first keys. Both arms retain the
  writer gate and verify the synchronized file against the overlay.

The two changes are tested together. This comparison cannot isolate
the CPU effect of borrowing. Each arm uses one fresh project and two
loopback TLS sessions. The first writes one warmup key and 1,024 groups
of 16 ordered 4 KiB values. The second is warmed before group 1,017
and reads a previous key, the new group's first key and the warmup key
at the marker. A post-ACK read must then find the new value. All grouped
values and the warmup are verified again after clean restart.

The driver allows either committed view during overlap. It checks one
key from the new group. Atomicity across all 16 keys is outside this
probe. This is a deliberately timed collision, not a random read
percentile. It does not cover sustained reader contention, power loss,
base folds or simultaneous writers. File selection and manifest sync
still require exclusive state.

## Reproduce

Use the source revision containing this experiment on Linux with disk
scratch, CPUs 2 and 3, cgroup v2 and the pinned Docker images available.

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-stage-readers"
r="$e/../2026-12-14-replay-readers"
work=$(mktemp -d /var/tmp/emda-stage.XXXXXXXX)
git archive HEAD Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e/../2026-12-14-delta-publish/build.sh" "$r/"*.py "$r/run.sh" "$e/driver.sh" "$work/"
cd "$work"
gzip -dc "$e/probe.patch.gz" | git apply -
sh build.sh
bash driver.sh "$work"
sha256sum -c SHA256SUMS inputs.sha256
python3 -B review.py
```

To check archived rows offline, copy this result directory to a fresh
temporary path, add replay.py, review.py and run.sh from replay-readers
and run `python3 -B review.py` there. The reviewer verifies the raw
archive, schedule, SDK and executable identities, reader timing and
restart counts.

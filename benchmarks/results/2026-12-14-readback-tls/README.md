# Economy delta readback over TLS

For small values the publication request spent less CPU on the server
in 11 of 12 pairs. At 4 KiB that result reversed, with more CPU in 9
of 12 pairs. The [local comparison](../2026-12-14-delta-readback/) saved
about 0.20 ms on 16,384 short keys. That is a small part of a large-value
publication. Keep the reduced copying, but do not count it as a fix for
the long write stall or as a sustained throughput gain.

All 48 clean restarts verified 786,432 inserted values plus 48 warmup
keys. There were no OOM events. The shared memory limit was reached
during the campaign. Counters are cumulative across both sizes.

| Value | Metric | A median | B median | Median paired change | B lower |
|---|---|---:|---:|---:|---:|
| 64 B | Publication ms | 18.133 | 17.015 | −9.70% | 9/12 |
| 64 B | Publication CPU ms | 12.925 | 11.661 | −12.22% | 11/12 |
| 64 B | Loop CPU ms | 228.450 | 228.126 | +0.19% | 6/12 |
| 64 B | Keys/s | 12,572 | 12,724 | −1.38% | 7/12 |
| 64 B | Request p99 ms | 2.241 | 2.282 | +2.44% | 5/12 |
| 64 B | First read ms | 79.071 | 77.998 | −4.12% | 8/12 |
| 64 B | Peak RSS MiB | 11.332 | 11.336 | +0.21% | 5/12 |
| 4 KiB | Publication ms | 147.402 | 147.725 | +2.74% | 5/12 |
| 4 KiB | Publication CPU ms | 132.043 | 135.156 | +1.74% | 3/12 |
| 4 KiB | Loop CPU ms | 715.064 | 676.989 | −5.36% | 8/12 |
| 4 KiB | Keys/s | 7,954 | 8,302 | +5.84% | 4/12 |
| 4 KiB | Request p99 ms | 3.352 | 3.382 | −6.13% | 8/12 |
| 4 KiB | First read ms | 204.109 | 202.362 | −4.44% | 8/12 |
| 4 KiB | Peak RSS MiB | 11.492 | 11.471 | −0.19% | 7/12 |

Changes are medians of 100 × (B/A − 1) per pair. Separate column
medians can move in the opposite direction. Only keys/s favors a higher
number. The switch first affects the final request at 64 B or request
1,017 of 1,024 at 4 KiB. Most of the timed loop therefore runs identical
code. Its variation puts the apparent 4 KiB throughput gain in context.

## Method

Linux x86-64 on Atlas, source 59040737 with a measurement-only switch.
Both arms run the same optimized executable and Python SDK. A uses the
owned stream comparison from 04342dd4, B uses the borrowed comparison.
The switch applies to publication and small-run verification on reopen.
The server and client share CPUs 2 and 3 and a 64 MiB cgroup without swap.
No external network is available in the measurement container.

Each size has 12 pairs (AB BA BA AB three times), always 64 B before
4 KiB. Each trial starts a new server and store. A persistent hybrid
TLS connection writes one warmup key followed by 1,024 atomic batches
of 16 ordered new keys. A deterministic 256-value pool bounds driver RAM.
The driver requires no run before request 1,024 (64 B) or 1,017 (4 KiB)
and one run afterwards. The publication metric times that entire request.
Loop throughput includes the file checks. Server CPU excludes client CPU.
Peak RSS is server VmHWM before shutdown. First read spans process launch,
readiness, a new TLS session and a warmup-key GET following clean shutdown.
Every inserted value is checked in order after that read.

This workload has one publication per process. Request p99 usually misses
it. The comparison covers neither power loss nor simultaneous writers.
Host pressure, filesystem sync latency and scheduling can mask small
effects. Results should not be extrapolated to a signed release.

## Reproduce

From a checkout with this report, use disposable disk storage on Linux
with the pinned build and Python images cached and CPUs 2 and 3 available.

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-readback-tls"
base="$e/../2026-12-14-delta-publish"
work=$(mktemp -d /var/tmp/emda-tlsrb.XXXXXXXX)
git archive 59040737 Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$base/build.sh" "$base/compare.py" "$e/run.sh" "$e/measure.sh" "$e/review.py" "$work/"
cd "$work"
gzip -dc "$e/probe.patch.gz" | git apply -
sh build.sh
sh measure.sh
sha256sum -c SHA256SUMS inputs.sha256
python3 -B review.py
```

To check the archived data offline, run `sha256sum -c SHA256SUMS`
and `python3 -B review.py` from this directory. The separate
`inputs.sha256` needs the build tree.

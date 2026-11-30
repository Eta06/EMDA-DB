# Request-aligned durable KV write phases on Pi 5

The embedded benchmark ran on Pi 5 NVMe ext4 on CPUs 0–1.
Each client committed 1,000 distinct keys and checked each
value immediately. Five rotated rounds used a reference
executable and the same instrumented executable with the
probe off and on. All 30 cases verified 285,000 exact pairs
after reopening. Probe output was emitted after the timed
write and then the Store was reopened for validation.

Each trace joins an individual request's measured write
time with its admission-to-flush queue time, log append and
preparation, both-file synchronization interval, index
publication and coordinator bookkeeping before wake. The
outside interval includes time before admission and after
the recorded pre-wake point. The group collection timer
overlaps the queue interval and is reported separately.
Each joined row was keyed by the benchmark's unique key.
The 95,000 traces contained every expected key exactly once
per probed case, and the measured phases fit inside the
matching request durations.

At three clients the median synchronization interval was
468.351 µs and its median share of the request was 95.5%.
At sixteen clients it was 477.313 µs and 86.1%. The median
outside interval rose from 6.6 to 37.2 µs as concurrency grew.
The sixteen-client p95 tail had a 526.0 µs queue p95.

Subtracting each request's observed queue time yields medians
of 483.147 and 530.054 µs at three and sixteen clients. This
arithmetic preserves the actual groups and storage intervals.
A scheduler change can alter all three. The sixteen-client
sync interval alone was above the SQLite 463.832 µs write p50
from the [separate matched comparison](../2026-11-30-kv-pi-inline-queue-matched/README.md).
The raw measurements justify studying completion bookkeeping
and physical synchronization separately.

Probe-on increased sixteen-client process CPU from 0.190 to
0.332 s compared with probe-off. This includes the trace
output and exact reopen check. Sixteen-client median wall time
rose from 572.02 to 577.70 ms. Treat the phase table as a
diagnostic. The matched uninstrumented matrices establish
the competitor outcomes.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | control | 491.2 / 516.8 / 586.2 | 1.5 / 2.3 / 3.5 | 508.68 | 5,898 | 0.066 | 3.50 |
| 3 | probe-off | 489.8 / 511.4 / 556.0 | 1.5 / 2.4 / 2.8 | 495.27 | 6,057 | 0.066 | 3.52 |
| 3 | probe-on | 491.0 / 515.6 / 556.0 | 1.6 / 2.4 / 3.3 | 502.91 | 5,965 | 0.094 | 3.67 |
| 16 | control | 556.1 / 641.8 / 715.8 | 1.4 / 16.1 / 35.0 | 569.27 | 28,106 | 0.190 | 7.66 |
| 16 | probe-off | 556.9 / 631.0 / 1064.2 | 1.4 / 14.9 / 33.5 | 572.02 | 27,971 | 0.190 | 7.12 |
| 16 | probe-on | 555.4 / 613.9 / 829.1 | 1.4 / 16.9 / 34.5 | 577.70 | 27,696 | 0.332 | 8.12 |

| Clients | Requests | Queue p50 / p95 (µs) | Append p50 / p95 (µs) | Sync p50 / p95 (µs) | Publication p50 / p95 (µs) | Outside p50 / p95 (µs) | Collection p50 / p95 (µs) | Median sync share |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | all (15,000) | 7.4 / 13.4 | 5.1 / 8.8 | 468.4 / 487.9 | 1.5 / 2.5 | 6.6 / 14.9 | 9.0 / 13.9 | 95.5% |
| 3 | at-or-above-p95 (751) | 10.3 / 72.6 | 7.0 / 15.5 | 491.5 / 1000.9 | 1.8 / 4.6 | 10.9 / 23.5 | 12.0 / 26.1 | 94.2% |
| 16 | all (80,000) | 23.4 / 44.3 | 7.3 / 10.9 | 477.3 / 497.7 | 6.5 / 10.7 | 37.2 / 98.8 | 37.4 / 52.0 | 86.1% |
| 16 | at-or-above-p95 (4,003) | 27.0 / 526.0 | 8.7 / 39.6 | 496.3 / 818.4 | 7.6 / 27.3 | 97.7 / 215.6 | 49.6 / 104.6 | 77.9% |

The [summary](summary.json) has request-weighted group-size
counts and full phase percentiles. The [raw archive](raw-results.tar.gz)
retains the exact samples, source recipe and build log.

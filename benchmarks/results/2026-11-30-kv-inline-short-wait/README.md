# Short busy waits for three-client durable KV collection

This one-inode KV experiment retains the existing collection
deadline. If the previous small-write group had two to four
members, the leader checks its readiness flag without holding
the coordinator lock for up to two, five, or ten microseconds.
If collection is still pending, the existing condition wait
uses the unspent part of the budget. Grouping, persistence and
publication rules stay the same. Control and variants share
one executable. SQLite 3.54.1 uses the pinned embedded binary,
WAL/FULL and a 15-second busy timeout.

Eleven rotations ran on Pi 5 NVMe ext4 and CPUs 0–1. Three
clients per case durably wrote and immediately read 1,000
distinct keys each. The 55 cases verified 165,000 exact pairs
after reopening. Warnings-denied all-target Clippy and 71
storage, quota, wake and transaction tests passed across the
settings.

| Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| inline | 463.31 / 497.22 / 524.22 | 1.35 / 2.07 / 3.69 | 474.05 | 6,328 | 0.051 | 3.47 |
| spin2 | 464.52 / 487.18 / 532.35 | 1.33 / 1.61 / 3.58 | 473.01 | 6,342 | 0.054 | 3.47 |
| spin5 | 465.37 / 493.42 / 522.46 | 1.35 / 2.06 / 2.72 | 472.83 | 6,345 | 0.056 | 3.45 |
| spin10 | 466.78 / 502.31 / 542.63 | 1.35 / 2.09 / 3.59 | 479.34 | 6,259 | 0.058 | 3.47 |
| sqlite | 464.28 / 1188.64 / 1265.83 | 4.33 / 7.22 / 10.17 | 2,195.91 | 1,366 | 0.100 | 5.06 |

| Mode | Reference | Write p50 wins | Write p99 wins | Completion wins | Median paired write p50 delta (µs) |
| --- | --- | ---: | ---: | ---: | ---: |
| spin2 | inline | 5/11 | 3/11 | 5/11 | +0.93 |
| spin2 | sqlite | 7/11 | 11/11 | 11/11 | -0.94 |
| spin5 | inline | 6/11 | 4/11 | 6/11 | -0.29 |
| spin5 | sqlite | 5/11 | 11/11 | 11/11 | +1.74 |
| spin10 | inline | 4/11 | 3/11 | 4/11 | +4.56 |
| spin10 | sqlite | 4/11 | 11/11 | 11/11 | +8.30 |

The two-microsecond variant led SQLite in seven of eleven paired
write medians, with a median paired difference under 1 µs. It
won five paired write medians against normal EMDA and had a higher
pooled p50 and p99. The five-microsecond variant won six medians
against regular EMDA with a paired difference below 0.3 µs, and
raised the pooled median. All three variants increased measured
process CPU. The regular collection mode stays in the candidate.

[Summary and paired deltas](summary.json) · [Raw results](raw-results.tar.gz)

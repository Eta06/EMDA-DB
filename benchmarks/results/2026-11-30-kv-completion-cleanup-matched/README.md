# Pi three-client completion cleanup against SQLite

The three-client mixed workload from the
[completion cleanup screen](../2026-11-30-kv-completion-cleanup/README.md)
was repeated on Pi 5 NVMe ext4 with CPUs 0–1. The two EMDA modes share
the screen's binary. The candidate enables the leader's post-flush
completion check and destruction of batch buffers outside the coordinator
lock. Both file syncs remain required. SQLite 3.54.1 ran with WAL/FULL,
the same 15-second busy timeout and the binary digest from the
[original comparison](../2026-11-30-kv-pi-inline-queue-matched/README.md).
Each case used 1,000 durable writes and immediate reads per client.

All 45 cases in 15 rotated rounds reopened and checked 135,000 exact
pairs. Percentiles use the pooled samples within each mode. CPU and
peak RSS cover the benchmark process through reopen verification.
All three modes ran embedded.

| Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| EMDA control | 490.91 / 525.83 / 576.61 | 1.54 / 2.45 / 3.57 | 497.65 | 6,028 | 0.066 | 3.45 |
| EMDA with both changes | 490.68 / 521.26 / 571.24 | 1.52 / 2.41 / 3.61 | 499.39 | 6,007 | 0.066 | 3.47 |
| SQLite 3.54.1 | 466.61 / 1,189.37 / 1,249.96 | 4.33 / 7.04 / 9.70 | 2,199.09 | 1,364 | 0.097 | 5.06 |

| Compared with candidate | Write p50 wins | Write p99 wins | Read p95 wins | Completion wins |
| --- | ---: | ---: | ---: | ---: |
| EMDA control | 6/15 | 7/15 | 8/15 | 7/15 |
| SQLite 3.54.1 | 1/15 | 15/15 | 15/15 | 15/15 |

The candidate's median paired write p50 was 3.80 µs slower than its
EMDA control and 25.13 µs slower than SQLite. Both changes remain
experimental. The matched three-client write median remains open.

[Summary and paired differences](summary.json) · [Raw results](raw-results.tar.gz)

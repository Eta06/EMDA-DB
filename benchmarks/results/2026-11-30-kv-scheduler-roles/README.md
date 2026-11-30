# Schedule EMDA's log sync worker and caller threads separately

This Pi 5 native NVMe ext4 trial follows the
[whole-process scheduling comparison](../2026-11-30-kv-pi-sched-batch/README.md).
It gives `SCHED_BATCH` to the log sync worker alone, the caller
threads alone, or both. The control runs both in `SCHED_OTHER`.
Every EMDA case runs the same packed preallocated Store executable
and the same diagnostic shim. The shim reads the log worker's
thread name at its first `fdatasync` and sets and verifies that
worker's selected policy and CPUs 0–1. It forwards every sync
to libc and does not change sync order or acknowledgement.
SQLite 3.54.1 WAL/FULL ran without the shim in `SCHED_OTHER`
with a 15-second busy timeout. Both engines used CPUs 0–1.

Five rotated rounds at three and sixteen clients each wrote
and immediately read 1,000 distinct keys per client. **All 50
cases verified 475,000 exact reopened pairs**. The log records
the expected policy transition in each of the 40 EMDA cases.
Percentiles pool samples. Window, CPU and peak RSS use round
medians. CPU and RSS include setup through verification.

| Clients | Variant | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA OTHER | 493.07 / 520.33 / 633.78 | 1.41 / 1.78 / 3.30 | 498.43 | 6,019 | 0.067 | 3.59 |
| 3 | EMDA worker BATCH | 492.48 / 583.59 / 2,421.98 | 1.52 / 3.07 / 6.07 | 518.93 | 5,781 | 0.067 | 3.61 |
| 3 | EMDA callers BATCH | 494.39 / 539.29 / 1,570.09 | 1.44 / 2.54 / 5.31 | 506.75 | 5,920 | 0.067 | 3.58 |
| 3 | EMDA all BATCH | 487.89 / 524.22 / 965.35 | 1.43 / 2.20 / 3.69 | 503.72 | 5,956 | 0.062 | 3.62 |
| 3 | SQLite OTHER | 490.68 / 1,194.74 / 1,479.68 | 4.26 / 17.57 / 22.94 | 2,302.37 | 1,303 | 0.123 | 5.11 |
| 16 | EMDA OTHER | 555.76 / 610.09 / 643.66 | 1.31 / 12.59 / 33.46 | 563.24 | 28,407 | 0.189 | 7.05 |
| 16 | EMDA worker BATCH | 562.41 / 678.07 / 1,487.66 | 1.37 / 10.20 / 34.17 | 579.22 | 27,623 | 0.192 | 7.05 |
| 16 | EMDA callers BATCH | 555.09 / 709.31 / 4,074.90 | 1.33 / 2.85 / 4.96 | 626.78 | 25,527 | 0.195 | 7.05 |
| 16 | EMDA all BATCH | 552.50 / 611.16 / 1,085.85 | 1.35 / 2.94 / 4.80 | 566.08 | 28,264 | 0.179 | 7.05 |
| 16 | SQLite OTHER | 465.70 / 1,148.94 / 1,440.76 | 4.39 / 15.56 / 21.87 | 10,338.12 | 1,548 | 0.608 | 10.12 |

| Clients | Variant | Reference | Paired p50 / p99 change (µs) | Paired window change (ms) | p50 / p99 / window wins |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | EMDA OTHER | SQLite OTHER | +16.69 / -796.74 | -1,782.27 | 2/5 / 5/5 / 5/5 |
| 3 | EMDA worker BATCH | EMDA OTHER | -3.78 / +394.07 | +12.44 | 4/5 / 2/5 / 2/5 |
| 3 | EMDA worker BATCH | SQLite OTHER | +13.06 / -572.15 | -1,783.43 | 2/5 / 4/5 / 5/5 |
| 3 | EMDA callers BATCH | EMDA OTHER | +2.67 / -11.63 | +8.32 | 2/5 / 4/5 / 2/5 |
| 3 | EMDA callers BATCH | SQLite OTHER | +23.83 / -933.31 | -1,808.54 | 2/5 / 4/5 / 5/5 |
| 3 | EMDA all BATCH | EMDA OTHER | -3.06 / +1.54 | +5.28 | 4/5 / 2/5 / 2/5 |
| 3 | EMDA all BATCH | SQLite OTHER | +13.63 / -698.65 | -1,701.24 | 2/5 / 4/5 / 5/5 |
| 16 | EMDA OTHER | SQLite OTHER | +87.89 / -798.00 | -9,777.68 | 0/5 / 5/5 / 5/5 |
| 16 | EMDA worker BATCH | EMDA OTHER | +10.06 / +23.98 | +15.98 | 1/5 / 1/5 / 1/5 |
| 16 | EMDA worker BATCH | SQLite OTHER | +96.31 / -774.02 | -9,756.57 | 0/5 / 3/5 / 5/5 |
| 16 | EMDA callers BATCH | EMDA OTHER | +0.00 / +1091.63 | +63.54 | 2/5 / 1/5 / 2/5 |
| 16 | EMDA callers BATCH | SQLite OTHER | +94.52 / +277.55 | -9,709.02 | 0/5 / 2/5 / 5/5 |
| 16 | EMDA all BATCH | EMDA OTHER | -0.50 / +2.74 | -2.42 | 3/5 / 2/5 / 4/5 |
| 16 | EMDA all BATCH | SQLite OTHER | +89.33 / -759.74 | -9,794.21 | 0/5 / 4/5 / 5/5 |

At sixteen clients, worker-only `SCHED_BATCH` raised EMDA's
paired write p50 by 10.06 µs. Caller-only scheduling kept the
paired median effectively unchanged and raised paired p99 by
1,091.63 µs. Both roles in `SCHED_BATCH` lowered paired p50 by
0.50 µs and raised paired p99 by 2.74 µs. The 21.71 µs paired
write-median reduction in the earlier whole-process trial did
not repeat here. Caller-only and whole-process batching reduced
sixteen-client pooled read p95, and whole-process batching
used less process CPU.

SQLite led every paired sixteen-client write median by 87.89
to 96.31 µs across the EMDA variants. Every EMDA variant still
completed every paired workload sooner than SQLite. At three
clients, worker-only batching reduced paired p50 by 3.78 µs
but raised paired p99 by 394.07 µs against EMDA's control.
EMDA led two of five three-client medians against SQLite
with each policy. The engine retains its default policy.

[Validated timings and policy counts](summary.json) · [Raw
measurements and replay files](raw-results.tar.gz)

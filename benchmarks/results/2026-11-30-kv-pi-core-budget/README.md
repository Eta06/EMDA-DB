# Durable KV with two and four CPUs on Pi 5

The same binary for each engine ran on CPUs 0–1 and on CPUs
0–3 on Raspberry Pi 5 NVMe ext4. EMDA used the preallocated
Store and independent commit boundary. Embedded SQLite 3.54.1
used WAL/FULL and a 15-second busy timeout. Each client issued
1,000 durable single-key writes with immediate readback.

Seven alternating rounds at three and sixteen clients ran all
four conditions. SQLite reached the busy timeout during one
sixteen-client case. The runner validated and retained the
37 finished cases and resumed at the failed position with the
original binaries and settings. All **56 cases verified
532,000 exact pairs** after reopening.

At sixteen clients, four CPUs lowered EMDA's paired write
median by 23.50 µs compared with two CPUs. Pooled p99 increased
from 2.41 to 2.90 ms. With equal four-CPU budgets, the
sixteen-client median gap to SQLite was 84.78 µs, down from
119.26 µs with two CPUs. SQLite led all seven paired medians
at sixteen clients and five of seven at three clients in
each CPU configuration. EMDA completed every paired
workload ahead of SQLite.

| Clients | Engine | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | emda-2 | 489.15 / 534.79 / 824.63 | 1.41 / 2.80 / 4.28 | 507.96 | 5,906 | 0.068 | 3.88 |
| 3 | sqlite-2 | 472.43 / 1,197.05 / 1,504.72 | 4.55 / 9.05 / 13.33 | 2,276.43 | 1,318 | 0.111 | 5.06 |
| 3 | emda-4 | 482.46 / 507.50 / 582.46 | 1.44 / 2.61 / 3.11 | 496.79 | 6,039 | 0.069 | 3.89 |
| 3 | sqlite-4 | 467.89 / 1,188.33 / 1,466.68 | 4.45 / 7.59 / 11.35 | 2,204.01 | 1,361 | 0.107 | 5.06 |
| 16 | emda-2 | 579.72 / 1,987.25 / 2,405.11 | 1.39 / 4.95 / 35.07 | 633.06 | 25,274 | 0.219 | 9.11 |
| 16 | sqlite-2 | 461.39 / 1,126.61 / 1,284.90 | 4.33 / 7.54 / 10.94 | 10,030.19 | 1,595 | 0.533 | 10.14 |
| 16 | emda-4 | 551.57 / 1,888.66 / 2,902.27 | 1.54 / 11.22 / 28.11 | 592.00 | 27,027 | 0.235 | 9.09 |
| 16 | sqlite-4 | 464.15 / 1,758.79 / 3,693.62 | 4.50 / 7.91 / 12.09 | 10,046.00 | 1,593 | 0.558 | 9.31 |

| Clients | Variant | Reference | Write p50 wins | Write p99 wins | Completion wins | Paired p50 change (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | emda-2 | sqlite-2 | 2/7 | 7/7 | 7/7 | +21.44 |
| 3 | emda-4 | sqlite-4 | 2/7 | 7/7 | 7/7 | +10.87 |
| 3 | emda-4 | emda-2 | 5/7 | 4/7 | 6/7 | -3.93 |
| 3 | sqlite-4 | sqlite-2 | 3/7 | 5/7 | 6/7 | +1.33 |
| 16 | emda-2 | sqlite-2 | 0/7 | 4/7 | 7/7 | +119.26 |
| 16 | emda-4 | sqlite-4 | 0/7 | 3/7 | 7/7 | +84.78 |
| 16 | emda-4 | emda-2 | 6/7 | 3/7 | 6/7 | -23.50 |
| 16 | sqlite-4 | sqlite-2 | 1/7 | 4/7 | 4/7 | +3.54 |

CPU and peak RSS cover setup through exact reopen verification.
[Verified results](summary.json) · [Raw samples, retry and analyzer](raw-results.tar.gz).

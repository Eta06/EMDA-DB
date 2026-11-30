# Notify completed durable KV writers after unlocking the queue

The probe preserves the preallocated embedded Store's independent
log and commit-boundary syncs. After sync and index publication,
the leader retires pending keys and marks completions under the
queue mutex. The candidate moves finished-writer notifications
out of that mutex. The existing queue-head and admission
notifications still use the mutex. Only the experiment binary
accepts the probe setting.

Pi 5 NVMe ext4 ran both EMDA builds and embedded SQLite 3.54.1
on CPUs 0–1. SQLite uses WAL/FULL with a 15-second busy timeout.
The control and candidate share an executable. The baseline
uses the published engine source at `65ba5b06`, which has the
same benchmark and engine sources as the experiment's starting
revision, `a86fd9f5`. Four rotated one-client rounds and eight
rounds each at three and sixteen clients wrote 1,000 keys per
client, with an immediate read after each write. Three alternating
rounds of each probe setting also wrote 4,096,000 keys each in
atomic 1,000-key requests. The **86 cases verified 25,200,000
exact pairs** after reopen, with zero retries. The probe passed
61 Linux storage, transaction, and waiter tests.

At sixteen clients the candidate improved paired p50 by **7.41 µs**
against the published engine and won seven of eight rounds.
Against the same-binary control the improvement was **4.83 µs**,
with five p50 wins and six completion wins in eight rounds.
Process CPU fell from 0.185 to 0.174 s and peak RSS rose from
6.98 to 7.16 MiB against that control. SQLite led all eight paired
write medians by 80.03 µs at the median, while EMDA completed
every paired workload sooner.

Against the same-binary control, the three-client paired write
p50 rose 4.57 µs. At 4,096,000 keys the candidate finished ahead
in one of three rounds. Median throughput fell from 785,348 to
774,666 keys/s and peak RSS rose from 360.78 to 383.69 MiB. These
runs support a narrower follow-up for larger groups of single
mutations. The published engine retains its current wake policy.

## Latency and resources

Latency percentiles pool request samples. Window, throughput, CPU
and RSS use per-run medians. CPU and RSS cover setup through exact
verification.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 473.54 / 488.44 / 500.07 | 1.41 / 1.67 / 2.37 | 482.51 | 2,072 | 0.037 | 2.98 |
| mixed | 1 | control | 471.93 / 501.28 / 622.96 | 1.30 / 2.72 / 4.13 | 481.69 | 2,076 | 0.038 | 2.98 |
| mixed | 1 | candidate | 478.65 / 556.76 / 1,090.94 | 1.33 / 7.85 / 11.37 | 498.96 | 2,004 | 0.044 | 2.98 |
| mixed | 1 | sqlite | 1,109.22 / 1,400.57 / 1,730.37 | 4.70 / 22.13 / 26.02 | 1,013.88 | 986 | 0.040 | 4.38 |
| mixed | 3 | baseline | 494.96 / 622.83 / 869.13 | 1.46 / 5.09 / 7.87 | 503.55 | 5,958 | 0.065 | 3.50 |
| mixed | 3 | control | 494.76 / 643.55 / 766.22 | 1.48 / 4.98 / 8.45 | 504.06 | 5,952 | 0.065 | 3.52 |
| mixed | 3 | candidate | 495.18 / 585.74 / 897.85 | 1.48 / 3.41 / 6.18 | 510.10 | 5,881 | 0.073 | 3.48 |
| mixed | 3 | sqlite | 481.44 / 1,197.35 / 1,564.72 | 4.37 / 13.83 / 23.00 | 2,266.42 | 1,324 | 0.109 | 5.06 |
| mixed | 16 | baseline | 555.20 / 761.66 / 1,402.11 | 1.39 / 13.61 / 34.81 | 570.70 | 28,036 | 0.187 | 7.16 |
| mixed | 16 | control | 548.15 / 729.00 / 1,368.05 | 1.33 / 13.83 / 33.87 | 559.87 | 28,578 | 0.185 | 6.98 |
| mixed | 16 | candidate | 542.29 / 661.54 / 1,043.20 | 1.30 / 4.26 / 29.44 | 552.95 | 28,936 | 0.174 | 7.16 |
| mixed | 16 | sqlite | 461.46 / 1,136.35 / 1,458.22 | 4.35 / 13.67 / 22.04 | 10,222.72 | 1,565 | 0.595 | 10.14 |
| batch | 16 | control | 19,932.62 / 27,282.94 / 33,407.33 | — | 5,215.52 | 785,348 | 7.615 | 360.78 |
| batch | 16 | candidate | 20,346.28 / 26,035.96 / 31,899.31 | — | 5,287.44 | 774,666 | 7.668 | 383.69 |

| Workload | Clients | Opponent | Paired p50 delta (µs) | p50 wins | p99 wins | Completion wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | +4.28 | 2/4 | 1/4 | 2/4 |
| mixed | 1 | control | +9.33 | 1/4 | 1/4 | 1/4 |
| mixed | 1 | sqlite | -644.09 | 4/4 | 3/4 | 4/4 |
| mixed | 3 | baseline | +5.40 | 3/8 | 4/8 | 3/8 |
| mixed | 3 | control | +4.57 | 3/8 | 2/8 | 3/8 |
| mixed | 3 | sqlite | +20.54 | 3/8 | 7/8 | 8/8 |
| mixed | 16 | baseline | -7.41 | 7/8 | 7/8 | 7/8 |
| mixed | 16 | control | -4.83 | 5/8 | 3/8 | 6/8 |
| mixed | 16 | sqlite | +80.03 | 0/8 | 7/8 | 8/8 |
| batch | 16 | control | +378.90 | 0/3 | 2/3 | 1/3 |

[Verified summary](summary.json) ·
[Raw results, probe patch, test log and benchmark scripts](raw-results.tar.gz)

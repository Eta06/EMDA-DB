# Notify outside the KV queue lock for larger single-write groups

This follow-up to the [unrestricted notification experiment](../2026-11-30-kv-notify-after-unlock/README.md)
limits the change to preallocated Store sync groups of at least four
small single-record mutations. It marks requests complete after both
independent file syncs and index publication, under the queue mutex.
The wake runs after releasing that mutex. Small groups and atomic
batch groups use the in-lock notification path.

Pi 5 NVMe ext4 ran embedded EMDA and embedded SQLite 3.54.1 on
CPUs 0–1. Both EMDA probe settings share one binary. The baseline
is the existing EMDA engine. SQLite uses WAL/FULL with a 15-second
busy timeout. The matrix ran four rotations at one client and
eight at three and sixteen. Each client wrote and immediately
read 1,000 keys. Each probe setting also ran three alternating
4,096,000-key cases, using 1,000-key atomic requests. The 86
cases verified **25,200,000 exact key/value pairs** on reopen with
zero retries. The probe passed 61 Linux storage and waiter tests.

At sixteen clients the candidate led the same-binary control by
**0.37 µs** on paired write median, with four wins in eight rounds.
Its pooled write p99 rose from **878 to 1,395 µs**. Median process
CPU fell from **0.185 to 0.174 s**, with peak RSS around 7.62 MiB
for both. SQLite led all eight write median comparisons, by
**92.64 µs** at the paired median. EMDA finished every one sooner.
The candidate led the published EMDA write median in five of
eight rounds and paired completion in four.

The three-client write median trailed SQLite by **27.22 µs** and
won two of eight rounds. Three-client and atomic-batch groups
are outside the change's eligibility. Their results describe
variation and any effect of the shared probe code. In the batch
runs the candidate reached 784,239 keys/s against 773,037 for the
same-binary control, with peak RSS rising from 353.98 to 386.33 MiB.
The published engine keeps its existing notification policy.

## Latency and resources

Latency percentiles pool request samples. Completion, throughput,
CPU and RSS use per-run medians. CPU and peak RSS cover setup
through exact reopen verification.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 475.91 / 505.31 / 866.35 | 1.46 / 3.37 / 5.59 | 482.95 | 2,071 | 0.038 | 2.98 |
| mixed | 1 | control | 475.22 / 578.52 / 615.76 | 1.37 / 8.09 / 9.46 | 490.08 | 2,040 | 0.044 | 2.97 |
| mixed | 1 | candidate | 477.72 / 493.68 / 507.24 | 1.35 / 1.67 / 2.43 | 486.15 | 2,057 | 0.038 | 2.98 |
| mixed | 1 | sqlite | 1,092.98 / 1,359.02 / 3,072.23 | 4.76 / 21.46 / 64.13 | 1,055.19 | 948 | 0.059 | 4.38 |
| mixed | 3 | baseline | 488.68 / 577.39 / 732.31 | 1.57 / 3.26 / 6.74 | 497.57 | 6,029 | 0.065 | 3.48 |
| mixed | 3 | control | 489.57 / 606.39 / 1,039.63 | 1.50 / 3.61 / 8.24 | 496.37 | 6,044 | 0.065 | 3.51 |
| mixed | 3 | candidate | 487.48 / 578.00 / 708.59 | 1.52 / 4.22 / 6.54 | 495.15 | 6,059 | 0.067 | 3.49 |
| mixed | 3 | sqlite | 468.52 / 1,207.76 / 1,562.72 | 4.39 / 16.76 / 22.67 | 2,238.11 | 1,340 | 0.132 | 5.06 |
| mixed | 16 | baseline | 564.79 / 778.89 / 1,382.16 | 1.35 / 7.98 / 33.31 | 581.06 | 27,536 | 0.187 | 6.77 |
| mixed | 16 | control | 556.05 / 654.96 / 878.16 | 1.33 / 17.02 / 34.41 | 569.59 | 28,091 | 0.185 | 7.62 |
| mixed | 16 | candidate | 559.48 / 742.03 / 1,395.27 | 1.33 / 3.94 / 30.55 | 570.96 | 28,023 | 0.174 | 7.62 |
| mixed | 16 | sqlite | 462.52 / 1,134.79 / 1,420.76 | 4.41 / 15.07 / 22.11 | 10,181.81 | 1,571 | 0.609 | 9.62 |
| batch | 16 | control | 20,174.63 / 26,897.19 / 35,604.80 | — | 5,298.58 | 773,037 | 7.710 | 353.98 |
| batch | 16 | candidate | 19,967.10 / 26,337.02 / 32,559.75 | — | 5,222.90 | 784,239 | 7.592 | 386.33 |

| Workload | Clients | Opponent | Paired p50 delta (µs) | p50 wins | p99 wins | Completion wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | +0.08 | 2/4 | 3/4 | 3/4 |
| mixed | 1 | control | -1.20 | 3/4 | 4/4 | 3/4 |
| mixed | 1 | sqlite | -618.62 | 4/4 | 4/4 | 4/4 |
| mixed | 3 | baseline | -2.81 | 5/8 | 4/8 | 3/8 |
| mixed | 3 | control | -2.86 | 4/8 | 4/8 | 3/8 |
| mixed | 3 | sqlite | +27.22 | 2/8 | 7/8 | 8/8 |
| mixed | 16 | baseline | -6.55 | 5/8 | 4/8 | 4/8 |
| mixed | 16 | control | -0.37 | 4/8 | 4/8 | 4/8 |
| mixed | 16 | sqlite | +92.64 | 0/8 | 5/8 | 8/8 |
| batch | 16 | control | -133.07 | 3/3 | 2/3 | 2/3 |

[Verified summary](summary.json) ·
[Raw results, probe patch, test log and benchmark scripts](raw-results.tar.gz)

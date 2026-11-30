# Select an opposite-CPU sync worker only for larger groups

This Pi 5 NVMe ext4 experiment follows the
[leader-relative worker trial](../2026-11-30-kv-relative-sync-worker/README.md).
The adaptive mode uses a flexible worker below eight log
records and sends larger groups to the opposite CPU at
dispatch. The threshold counts top-level log records. One
atomic batch remains one top-level record. Both independent
file syncs must succeed before publication and acknowledgement.

All builds used CPUs 0–1. The flexible and adaptive modes run
in the same executable. Packed EMDA and SQLite 3.54.1 WAL/FULL
used pinned controls, with SQLite's 15-second busy timeout.
The mixed workload used 1,000 single-key writes and immediate
reads per client. The batch workload used 16 clients and atomic
1,000-key writes through 1,024,000 keys per case. **All 96 cases
verified 12,864,000 exact pairs** on reopen. Warnings-denied
all-target Clippy and 52 tests passed.

The adaptive route raised the sixteen-client paired single-key
median by 3.93 µs versus the same executable's flexible worker
and by 3.41 µs versus current EMDA. SQLite led every paired
write median at sixteen clients. The adaptive build finished
ahead of SQLite in every paired workload.

At one client the adaptive build trailed current EMDA on
paired median by 117.28 µs. The flexible build also regressed
in that cell. Three-client paired medians against current EMDA
moved by −4.31 µs, while pooled p99 increased from 1.061 to
1.351 ms. In the batch tier the adaptive build lost all paired
p50, p99 and completion measurements against flexible. Its
second batch round contained 64 requests longer than 100 ms,
which drove pooled p99 to 432 ms. The engine keeps its
existing dispatch policy.

| Workload | Clients | Build | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) | Reopen and verify (ms) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | EMDA current | 477.37 / 876.92 / 1012.68 | 1.50 / 5.48 / 10.39 | 528.40 | 1,893 | 0.054 | 2.97 | 3.27 |
| mixed | 1 | flexible worker | 592.39 / 1172.28 / 2135.90 | 2.65 / 15.54 / 23.46 | 673.30 | 1,485 | 0.103 | 2.97 | 3.63 |
| mixed | 1 | adaptive worker | 601.89 / 986.35 / 1051.78 | 1.55 / 4.09 / 7.80 | 587.68 | 1,702 | 0.049 | 3.06 | 4.01 |
| mixed | 1 | SQLite | 1167.74 / 1672.79 / 2016.29 | 5.67 / 9.74 / 29.32 | 1,132.70 | 883 | 0.053 | 4.38 | — |
| mixed | 3 | EMDA current | 492.61 / 740.54 / 1060.68 | 1.46 / 3.30 / 4.65 | 526.48 | 5,698 | 0.071 | 3.50 | 4.67 |
| mixed | 3 | flexible worker | 491.02 / 873.44 / 1335.03 | 1.50 / 3.11 / 4.63 | 507.42 | 5,912 | 0.071 | 3.50 | 4.61 |
| mixed | 3 | adaptive worker | 492.81 / 851.50 / 1350.74 | 1.48 / 3.78 / 6.02 | 520.32 | 5,766 | 0.074 | 3.59 | 4.84 |
| mixed | 3 | SQLite | 502.17 / 1272.40 / 1952.38 | 4.41 / 12.30 / 22.13 | 2,215.63 | 1,354 | 0.109 | 5.06 | — |
| mixed | 16 | EMDA current | 554.42 / 705.09 / 1823.98 | 1.37 / 13.37 / 35.35 | 599.97 | 26,668 | 0.205 | 6.67 | 16.70 |
| mixed | 16 | flexible worker | 560.39 / 700.46 / 1704.33 | 1.35 / 11.39 / 34.05 | 640.31 | 24,988 | 0.190 | 6.78 | 17.33 |
| mixed | 16 | adaptive worker | 561.18 / 905.81 / 2403.66 | 1.37 / 7.65 / 28.98 | 576.56 | 27,751 | 0.198 | 7.16 | 17.02 |
| mixed | 16 | SQLite | 461.81 / 1176.83 / 1988.12 | 4.43 / 9.00 / 14.76 | 10,223.42 | 1,565 | 0.559 | 10.14 | — |
| batch | 16 | EMDA current | 22468.97 / 27999.23 / 31386.61 | — | 1,448.84 | 706,770 | 2.262 | 106.16 | 940.19 |
| batch | 16 | flexible worker | 21323.86 / 25169.88 / 27654.58 | — | 1,353.71 | 756,442 | 2.179 | 107.77 | 948.40 |
| batch | 16 | adaptive worker | 22813.78 / 30289.04 / 432344.02 | — | 1,463.50 | 699,693 | 2.234 | 110.42 | 947.94 |
| batch | 16 | SQLite | 2801.79 / 13305.02 / 1134167.86 | — | 4,058.47 | 252,312 | 1.825 | 11.17 | — |

| Workload | Clients | Build | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | EMDA current | SQLite | 5/5 | 5/5 | 5/5 | -661.30 |
| mixed | 1 | flexible worker | EMDA current | 1/5 | 1/5 | 1/5 | +157.07 |
| mixed | 1 | adaptive worker | flexible worker | 1/5 | 3/5 | 2/5 | +42.07 |
| mixed | 1 | adaptive worker | EMDA current | 2/5 | 2/5 | 1/5 | +117.28 |
| mixed | 1 | adaptive worker | SQLite | 5/5 | 5/5 | 5/5 | -623.98 |
| mixed | 3 | EMDA current | SQLite | 2/9 | 8/9 | 9/9 | +21.28 |
| mixed | 3 | flexible worker | EMDA current | 5/9 | 4/9 | 3/9 | -2.91 |
| mixed | 3 | adaptive worker | flexible worker | 4/9 | 4/9 | 3/9 | +1.24 |
| mixed | 3 | adaptive worker | EMDA current | 5/9 | 3/9 | 4/9 | -4.31 |
| mixed | 3 | adaptive worker | SQLite | 2/9 | 9/9 | 9/9 | +29.46 |
| mixed | 16 | EMDA current | SQLite | 0/7 | 5/7 | 7/7 | +93.02 |
| mixed | 16 | flexible worker | EMDA current | 3/7 | 4/7 | 2/7 | +2.59 |
| mixed | 16 | adaptive worker | flexible worker | 3/7 | 4/7 | 3/7 | +3.93 |
| mixed | 16 | adaptive worker | EMDA current | 3/7 | 3/7 | 3/7 | +3.41 |
| mixed | 16 | adaptive worker | SQLite | 0/7 | 4/7 | 7/7 | +96.91 |
| batch | 16 | EMDA current | SQLite | 0/3 | 3/3 | 3/3 | +20196.16 |
| batch | 16 | flexible worker | EMDA current | 2/3 | 2/3 | 2/3 | -1176.76 |
| batch | 16 | adaptive worker | flexible worker | 0/3 | 0/3 | 0/3 | +1365.03 |
| batch | 16 | adaptive worker | EMDA current | 2/3 | 1/3 | 1/3 | -332.70 |
| batch | 16 | adaptive worker | SQLite | 0/3 | 3/3 | 3/3 | +19863.45 |

On AtlasServer, the separate file-level route fixture exercised
group sizes 1, 7, 8, 7, 16 and 1. It observed the flexible
worker's two-CPU mask below the threshold and the fixed
opposite CPU at and above it. Both file syncs completed and
the check reopened 40 exact records and the final boundary.
The raw archive includes the test fixture and measured route.

[Verified benchmark results](summary.json) ·
[Verified route](route-summary.json) ·
[Raw requests, build and replay](raw-results.tar.gz).

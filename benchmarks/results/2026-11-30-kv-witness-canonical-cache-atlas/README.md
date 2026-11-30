# Compare the commit witness with its expected bytes

The candidate keeps the canonical bytes for the current
commit boundary in memory. It still reads the marker during
verification and advancement. The common case compares all
36 bytes. A mismatch goes through the existing decoder so
malformed markers and valid markers at another offset retain
their original errors. The cached boundary advances only
after the marker write and required sync complete. Both EMDA
builds keep the independent commit boundary and on-disk format.

AtlasServer ran five rotated rounds at one, three and
sixteen clients on ext4 and CPUs 0–1. Each client wrote
1,000 keys and immediately checked each readback. SQLite
3.54.1 used embedded WAL/FULL with a fifteen-second busy
timeout. All 45 cases verified 300,000 exact reopened pairs.
Warnings-denied all-target Clippy and 44 tests passed.
The added marker test flipped one bit at each byte position
and also checked a valid older boundary. CPU and RSS cover
setup and verification.

| Workload | Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 502.05 / 792.42 / 1,195.41 | 4.28 / 13.89 / 20.41 | 524.51 | 1,907 | 0.080 | 3.62 |
| mixed | 1 | candidate | 522.39 / 737.75 / 1,087.46 | 4.47 / 14.88 / 19.69 | 508.36 | 1,967 | 0.087 | 3.71 |
| mixed | 1 | sqlite | 949.60 / 1,419.96 / 2,051.25 | 9.19 / 15.99 / 29.39 | 908.93 | 1,100 | 0.112 | 4.92 |
| mixed | 3 | baseline | 567.76 / 749.44 / 950.29 | 3.73 / 8.11 / 16.03 | 579.05 | 5,181 | 0.148 | 4.37 |
| mixed | 3 | candidate | 569.87 / 759.25 / 1,075.49 | 3.73 / 8.06 / 15.91 | 590.35 | 5,082 | 0.162 | 4.44 |
| mixed | 3 | sqlite | 418.87 / 1,168.51 / 1,539.02 | 8.29 / 13.31 / 27.15 | 1,900.89 | 1,578 | 0.257 | 5.66 |
| mixed | 16 | baseline | 707.51 / 1,421.84 / 1,712.05 | 1.71 / 6.97 / 23.08 | 831.11 | 19,251 | 0.417 | 9.62 |
| mixed | 16 | candidate | 722.60 / 1,448.40 / 1,922.07 | 1.73 / 6.98 / 25.00 | 810.25 | 19,747 | 0.398 | 9.55 |
| mixed | 16 | sqlite | 390.38 / 1,117.46 / 2,102.23 | 8.37 / 13.43 / 30.60 | 8,507.22 | 1,881 | 1.244 | 10.86 |

| Workload | Clients | Candidate against | p50 wins | p99 wins | Completion wins | CPU wins | Peak RSS wins |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | baseline | 2/5 | 1/5 | 3/5 | 2/5 | 1/5 |
| mixed | 1 | sqlite | 5/5 | 5/5 | 5/5 | 5/5 | 5/5 |
| mixed | 3 | baseline | 3/5 | 2/5 | 3/5 | 3/5 | 1/5 |
| mixed | 3 | sqlite | 0/5 | 5/5 | 5/5 | 5/5 | 5/5 |
| mixed | 16 | baseline | 2/5 | 2/5 | 2/5 | 2/5 | 5/5 |
| mixed | 16 | sqlite | 0/5 | 2/5 | 5/5 | 5/5 | 5/5 |

The candidate did not consistently improve the write median
against baseline at any client count. At sixteen clients
its pooled median rose from 708 to 723 µs and pooled p99
from 1,712 to 1,922 µs. It won only two paired medians and
two paired completion windows against baseline. SQLite won
the three- and sixteen-client write medians in all rounds.
EMDA completed every paired SQLite workload sooner. The
candidate remains an experiment.

[Summary and paired deltas](summary.json) · [Raw results and source](raw-results.tar.gz)

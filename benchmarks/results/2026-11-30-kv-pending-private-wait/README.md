# Combine encoded pending keys with private completion waits

The combined candidate uses [keys from encoded records](../2026-11-30-kv-encoded-pending/README.md)
and starts [private completion waits](../2026-11-30-kv-small-private-wait/README.md)
at a previous group size of two. The encoded-only and combined
modes share a separately built executable. The private-wait-only
and packed controls use their prior pinned binaries. All EMDA
modes still synchronize the independent log and boundary before
index publication and acknowledgement.

On Pi 5 NVMe ext4, all engines used CPUs 0–1. SQLite 3.54.1
used WAL/FULL and a 15-second busy timeout. Nine rotated rounds
at three clients and seven at sixteen wrote and immediately read
1,000 distinct keys per client. **All 80 cases verified 695,000
exact key/value pairs on reopen**. All-target Clippy and 52
selected tests passed with both changes enabled.

At sixteen clients the combined mode led the packed control
on p50 and completion in six of seven pairs. Its paired median
improvement was 7.52 µs. It lost all seven write medians to
SQLite, by 86.67 µs on the median of paired differences.
The combined median was 1.22 µs higher than encoded-only
in paired observations, so this rotation does not show additive
p50 savings. At three clients its pooled p99 rose from 572
to 1,025 µs and median process CPU rose from 0.065 to 0.078 s
versus the packed control. It finished sooner in two of nine
paired rounds versus the packed control and in every round
versus SQLite. The combined mode remains experimental.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA current | 485.09 / 513.09 / 572.24 | 1.44 / 2.06 / 3.20 | 494.83 | 6,063 | 0.065 | 3.50 |
| 3 | encoded pending | 486.74 / 607.20 / 991.89 | 1.43 / 4.28 / 7.98 | 494.26 | 6,070 | 0.064 | 3.50 |
| 3 | private from 2 | 489.83 / 529.02 / 765.85 | 1.44 / 2.78 / 3.76 | 498.92 | 6,013 | 0.068 | 3.50 |
| 3 | combined | 488.57 / 630.65 / 1024.55 | 1.50 / 5.76 / 8.87 | 505.32 | 5,937 | 0.078 | 3.50 |
| 3 | SQLite | 495.02 / 1196.81 / 1483.76 | 4.41 / 13.17 / 22.33 | 2,220.40 | 1,351 | 0.110 | 5.06 |
| 16 | EMDA current | 555.70 / 646.15 / 1145.85 | 1.35 / 10.07 / 34.06 | 575.87 | 27,784 | 0.192 | 6.72 |
| 16 | encoded pending | 556.04 / 784.98 / 1531.33 | 1.35 / 6.41 / 30.45 | 570.65 | 28,038 | 0.183 | 6.78 |
| 16 | private from 2 | 555.44 / 632.04 / 1133.35 | 1.31 / 9.09 / 33.44 | 567.04 | 28,217 | 0.191 | 7.17 |
| 16 | combined | 550.26 / 702.61 / 1110.92 | 1.31 / 5.20 / 29.65 | 560.49 | 28,546 | 0.184 | 7.17 |
| 16 | SQLite | 460.31 / 1129.48 / 1485.33 | 4.39 / 11.50 / 20.72 | 10,209.96 | 1,567 | 0.598 | 10.14 |

| Clients | Mode | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | EMDA current | SQLite | 3/9 | 9/9 | 9/9 | +15.07 |
| 3 | combined | EMDA current | 4/9 | 3/9 | 2/9 | +4.98 |
| 3 | combined | SQLite | 2/9 | 6/9 | 9/9 | +20.20 |
| 3 | encoded pending | EMDA current | 3/9 | 3/9 | 3/9 | +3.11 |
| 3 | private from 2 | EMDA current | 2/9 | 3/9 | 4/9 | +3.48 |
| 3 | combined | encoded pending | 3/9 | 2/9 | 2/9 | +6.37 |
| 3 | combined | private from 2 | 4/9 | 2/9 | 2/9 | +0.20 |
| 16 | EMDA current | SQLite | 0/7 | 5/7 | 7/7 | +97.72 |
| 16 | combined | EMDA current | 6/7 | 5/7 | 6/7 | -7.52 |
| 16 | combined | SQLite | 0/7 | 6/7 | 7/7 | +86.67 |
| 16 | encoded pending | EMDA current | 4/7 | 4/7 | 3/7 | -2.00 |
| 16 | private from 2 | EMDA current | 5/7 | 4/7 | 5/7 | -4.65 |
| 16 | combined | encoded pending | 3/7 | 3/7 | 5/7 | +1.22 |
| 16 | combined | private from 2 | 5/7 | 4/7 | 4/7 | -2.33 |

The upper table pools request latencies across rounds. The
lower table compares each same-round result. CPU and peak RSS
include setup through reopen verification.

[Verified measurements](summary.json) ·
[Exact samples, generator inputs and build logs](raw-results.tar.gz).

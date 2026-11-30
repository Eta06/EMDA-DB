# Selective ext4 data journaling on Pi 5 NVMe

This diagnostic ran on the Pi's native NVMe ext4 filesystem
with Linux 6.12.47 and CPUs 0–1. In each disposable fixture the
driver enabled `chattr +j` on neither file, the log alone, the
boundary alone, or both files. It checked each flag before the
run. All variants used the same mount options, identical file
sizes and distinct inodes.

Each operation overwrote a 36-byte boundary and appended one
group of synthetic 112-byte records within the preallocated
log. The probe ran two parallel `fdatasync` calls and waited
for both. Across twelve rotated rounds at both group sizes,
all **96 cases** reopened and verified **638,400 records
and 96 final boundaries** byte-for-byte.

Percentiles pool 8,400 operations per row. Rate, process CPU
and peak RSS are medians across rounds. CPU and RSS cover setup
through verification.

| Records per group | Journaling | Write and sync p50 / p95 / p99 (µs) | Groups/s | CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | Default | 470.57 / 500.17 / 567.00 | 2,058 | 23.52 | 12.39 |
| 3 | Log only | 471.48 / 511.80 / 622.44 | 2,085 | 25.77 | 12.39 |
| 3 | Boundary only | 468.11 / 497.30 / 532.67 | 2,114 | 23.33 | 12.14 |
| 3 | Both | 468.06 / 502.30 / 573.18 | 2,089 | 25.23 | 12.39 |
| 16 | Default | 469.83 / 493.31 / 525.70 | 2,118 | 27.97 | 14.89 |
| 16 | Log only | 471.44 / 496.48 / 562.28 | 2,093 | 27.92 | 14.89 |
| 16 | Boundary only | 474.07 / 502.83 / 771.74 | 2,040 | 27.97 | 14.89 |
| 16 | Both | 467.76 / 493.13 / 775.31 | 2,095 | 28.04 | 14.89 |

| Records per group | Journaling | Paired median p50 / p95 / p99 change (µs) | Paired wins p50 / p95 / p99 |
| ---: | --- | ---: | ---: |
| 3 | Log only | -2.06 / -0.07 / +2.79 | 7/12 / 6/12 / 6/12 |
| 3 | Boundary only | -3.33 / -10.26 / -21.60 | 8/12 / 9/12 / 9/12 |
| 3 | Both | -5.80 / -5.88 / -17.02 | 8/12 / 7/12 / 7/12 |
| 16 | Log only | -1.55 / +0.87 / -0.40 | 7/12 / 5/12 / 6/12 |
| 16 | Boundary only | +5.99 / +3.61 / +9.80 | 5/12 / 4/12 / 4/12 |
| 16 | Both | -2.03 / +0.58 / +0.15 | 7/12 / 5/12 / 6/12 |

Boundary-only journaling lowered the three-record paired p99 by
21.60 µs in 9/12 rounds. At sixteen records the paired median
rose by 5.99 µs and the pooled p99 rose by 246.04 µs.
Log-only journaling lowered sixteen-record paired p50 by 1.55 µs,
with a higher pooled p99. Journaling both files lowered
sixteen-record paired p50 by 2.03 µs and raised pooled p99.

This probe measures the file write and sync path. It excludes
the engine's queue, index publication, readback and client
completion. The prior [native engine trial](../2026-11-30-kv-native-file-journal/README.md)
measured both-file journaling through the actual Store and still
trailed SQLite on both concurrent write medians. The
[phase trace](../2026-11-30-kv-packed-phase-trace/README.md)
estimated a 102.39 µs median saving at sixteen clients to reach
SQLite while holding other request costs fixed. None of the
tested selective file settings approached that saving in this
screen. This experiment used clean reopens and did not change
the engine or deployment defaults.

[Summary and paired measurements](summary.json) · [Raw samples and replay](raw-results.tar.gz)

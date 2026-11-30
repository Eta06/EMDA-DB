# Collection targets for one-inode durable KV

Nine rotations on Raspberry Pi 5 NVMe ext4 used CPUs 0–1.
Sixteen clients each wrote 1,000 distinct 64-byte values and
checked an immediate read after each durable write. All 45 cases
verified 720,000 exact pairs after reopening.

The EMDA modes share one executable and the experimental
[one-inode boundary](../2026-11-30-kv-one-inode/README.md). The
regular inline mode waits for the previous group size or the
existing collection timeout. The cap12 and cap8 variants reduce
the collection target only when the previous group has at least
eight small writes. Immediate skips collection at that same
threshold. All modes can include more writes already queued
than the collection target. The durable sync, queue admission,
publication order, and recovery checks are identical.
SQLite 3.54.1 uses the pinned embedded binary, WAL/FULL,
and a 15-second busy timeout.

Warnings-denied all-target Clippy passed. The build ran 71 storage
and transaction tests in total, including wake failure and
greater-than-one-group checks and three one-inode regressions
for each cap setting.

| Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| inline | 528.31 / 584.48 / 640.61 | 1.30 / 6.85 / 25.93 | 536.72 | 29,811 | 0.173 | 7.17 |
| cap12 | 539.68 / 1070.16 / 1147.78 | 1.37 / 4.43 / 23.46 | 644.98 | 24,807 | 0.189 | 7.17 |
| cap8 | 967.59 / 1056.66 / 2208.66 | 1.35 / 2.81 / 8.31 | 927.09 | 17,258 | 0.207 | 7.56 |
| immediate | 962.20 / 1041.13 / 1107.96 | 1.33 / 2.57 / 5.61 | 938.88 | 17,042 | 0.208 | 7.17 |
| sqlite | 458.91 / 1120.66 / 1225.53 | 4.33 / 7.09 / 10.24 | 10,019.30 | 1,597 | 0.501 | 10.14 |

| Mode | Reference | Write p50 wins | Write p99 wins | Read p95 wins | Completion wins |
| --- | --- | ---: | ---: | ---: | ---: |
| cap12 | inline | 3/9 | 0/9 | 5/9 | 0/9 |
| cap12 | sqlite | 0/9 | 8/9 | 8/9 | 9/9 |
| cap8 | inline | 0/9 | 0/9 | 9/9 | 0/9 |
| cap8 | sqlite | 0/9 | 5/9 | 9/9 | 9/9 |
| immediate | inline | 0/9 | 0/9 | 9/9 | 0/9 |
| immediate | sqlite | 0/9 | 9/9 | 9/9 | 9/9 |

All three collection caps lost completion and write p99 in every
paired round against the regular inline mode. The cap12 mode
raised pooled write p99 by about 507 µs. The cap8 and immediate
modes lowered read p95 and increased pooled write p50 by more
than 430 µs. Every tested inline mode completed ahead of SQLite,
which retained the lower write median. This result keeps the
existing collection policy in the experimental one-inode path.

[Summary and paired deltas](summary.json) · [Raw results and source](raw-results.tar.gz)

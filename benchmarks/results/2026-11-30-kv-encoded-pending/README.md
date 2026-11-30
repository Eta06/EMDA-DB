# Derive queued KV keys from encoded records

The candidate reads a single mutation's key from its immutable
encoded record and keeps pending keys in the packed representation.
It no longer allocates a separate key vector and a one-item
change vector for each single mutation. Batch child location
preparation stays in place. The record format, lock, append order,
file synchronization and publication gate are unchanged.

Pi 5 NVMe ext4 ran the packed control, candidate and embedded
SQLite 3.54.1 WAL/FULL with a 15-second busy timeout, pinned to
CPUs 0–1. Nine rotations at three clients and seven at sixteen
wrote and immediately read 1,000 distinct keys per client.
**All 48 cases verified 417,000 exact pairs** after reopen.
Warnings-denied all-target Clippy and 52 tests passed.

At sixteen clients, the candidate cut the paired median by
9.61 µs versus the packed control and completed faster in six
of seven pairs. Pooled p99 fell from 1,333 to 922 µs, with four
paired wins, and median process CPU fell from 0.193 to 0.185 s.
SQLite led all seven sixteen-client medians by 79.85 µs on the
median of paired differences. At three clients, the candidate
trailed the control by 8.94 µs and led one of nine paired medians.
Both EMDA builds led SQLite's three-client median in five
rounds, while earlier packed-index matrices gave SQLite a
three-client lead. The three-client competitor advantage
has yet to replicate consistently. The candidate remains
experimental.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA current | 481.57 / 508.83 / 720.79 | 1.46 / 1.98 / 5.61 | 488.88 | 6,136 | 0.066 | 3.50 |
| 3 | encoded pending | 492.02 / 564.81 / 669.94 | 1.43 / 2.78 / 6.15 | 502.82 | 5,966 | 0.065 | 3.48 |
| 3 | SQLite | 508.70 / 1206.59 / 1635.76 | 4.78 / 16.72 / 21.82 | 2,312.90 | 1,297 | 0.148 | 5.06 |
| 16 | EMDA current | 555.09 / 746.96 / 1332.76 | 1.37 / 13.96 / 34.65 | 570.18 | 28,062 | 0.193 | 7.17 |
| 16 | encoded pending | 546.48 / 606.18 / 922.26 | 1.33 / 11.37 / 31.98 | 567.23 | 28,207 | 0.185 | 7.17 |
| 16 | SQLite | 464.81 / 1144.90 / 1458.33 | 4.39 / 13.59 / 21.46 | 10,237.34 | 1,563 | 0.616 | 9.62 |

| Clients | Mode | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | EMDA current | SQLite | 5/9 | 8/9 | 9/9 | -35.22 |
| 3 | encoded pending | EMDA current | 1/9 | 2/9 | 3/9 | +8.94 |
| 3 | encoded pending | SQLite | 5/9 | 8/9 | 9/9 | -17.39 |
| 16 | EMDA current | SQLite | 0/7 | 4/7 | 7/7 | +95.04 |
| 16 | encoded pending | EMDA current | 4/7 | 4/7 | 6/7 | -9.61 |
| 16 | encoded pending | SQLite | 0/7 | 6/7 | 7/7 | +79.85 |

## Durability and compatibility checks

On AtlasServer, four cases held or failed the actual sync of
either file. The other sync completed while the target was held,
and no caller acknowledgement arrived until the target succeeded.
An injected EIO on either file returned an unknown outcome and
the instance rejected further operations. Reopen verified 260
exact pairs with 8-, 15-, 16- and 1,024-byte keys.

The current and candidate builds also wrote, reopened, appended
and verified each other's logs in both directions, checking 320
exact pairs. The first compatibility build reused a cache artifact
and produced identical executables. The replacement control used an
independent Cargo target and produced a distinct executable before
the successful cross-open. These checks are same-boot fault and
compatibility tests.

[Verified measurements](summary.json) ·
[Exact request samples, fault traces, source and commands](raw-results.tar.gz).

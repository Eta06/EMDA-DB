# Packed SQL scans beyond the overlay limit

The [persisted projection experiment](../2026-11-29-sql-persistent-refresh/README.md)
previously limited refresh using the total log growth since the original
packed file. The new experiment verifies each incremental window
individually. The already verified in-process state remains bound to the
same open log object. A new refresh still goes through the canonical
record reader and existing transaction validation. Each replay window
is limited to 1 MiB and normal incremental work is limited to 4,096
operations. A different log handle, oversized window or metadata
change takes the canonical path.

The overlay retains at most 1,024 changed keys. On the next distinct key,
the prototype reads the current canonical rows once through the same
transaction and builds a new in-process projection. The read set must
validate before the new projection can replace the old one. Its
successors can resume incremental refresh at the new bound. A repeated
write to a key already in the overlay does not increase its size.
The original persistent file is still used for initial activation.
The rebuilt projection is temporary, so restart after prolonged
churn can still require publishing a new file.

The internal test verifies a real projection replacement on key
1,025 and an incremental refresh on key 1,026. A separate test
exceeds 1 MiB and 4,096 total appended operations in small verified
windows while repeatedly changing one projected row. It confirms that
the same block file remains active and that explicit activation of the
aged original file respects its existing admission limit. The test for
incompatible DDL and the 16 targeted integration checks also passed.
Library and benchmark Clippy passed with warnings denied.

## Sustained update and filter

All four modes seed 50,000 rows. A run commits 1,400 durable updates
to distinct primary keys, issuing a prepared filter after each update.
Every answer is checked against an independent running sum. The drop
control uses incremental refresh until the overlay fills and then
takes the canonical path. The rebuild mode regenerates the blocks at
the same boundary. In both cases initial file publication and
activation precede timing. The ordinary-store control has no
projection. SQLite 3.49.1 uses WAL with `synchronous=FULL`,
`fullfsync=ON`, no mmap and an 8 MiB page cache. The Pi uses NVMe ext4
and CPUs 0–1. macOS uses its ordinary fixture volume.

Each host runs the modes in forward and reverse order. There are
2,048 paired write/read samples before the threshold and 750 after
per mode. The threshold itself is one observation per run, so its
two values are reported separately below. The paired total is formed
from each adjacent write and read.

| Host | Mode | Phase | Write p50 / p95 (ms) | Filter p50 / p95 (ms) | Paired total p50 / p95 (ms) |
| --- | --- | --- | ---: | ---: | ---: |
| mac | normal | before | 3.110 / 4.043 | 2.214 / 2.633 | 5.196 / 6.272 |
| mac | normal | after | 2.951 / 3.947 | 2.161 / 2.515 | 5.105 / 6.150 |
| mac | drop | before | 2.789 / 4.164 | 1.193 / 1.901 | 3.992 / 5.960 |
| mac | drop | after | 2.813 / 3.984 | 2.303 / 3.174 | 5.092 / 6.835 |
| mac | rebuild | before | 2.599 / 4.216 | 1.179 / 1.881 | 3.887 / 5.981 |
| mac | rebuild | after | 1.257 / 3.540 | 1.128 / 1.580 | 2.365 / 4.879 |
| mac | sqlite | before | 2.187 / 3.749 | 2.010 / 2.290 | 4.029 / 5.666 |
| mac | sqlite | after | 2.478 / 3.656 | 2.185 / 2.845 | 4.673 / 5.948 |
| pi | normal | before | 1.205 / 1.398 | 8.973 / 10.113 | 10.183 / 11.801 |
| pi | normal | after | 1.205 / 1.425 | 9.542 / 10.838 | 10.731 / 12.331 |
| pi | drop | before | 1.079 / 1.366 | 1.421 / 1.746 | 2.499 / 3.112 |
| pi | drop | after | 1.202 / 1.343 | 9.505 / 10.178 | 10.702 / 11.730 |
| pi | rebuild | before | 1.091 / 1.201 | 1.446 / 1.539 | 2.527 / 2.696 |
| pi | rebuild | after | 1.072 / 1.148 | 1.407 / 1.472 | 2.493 / 2.601 |
| pi | sqlite | before | 1.103 / 1.366 | 2.808 / 2.970 | 3.912 / 4.362 |
| pi | sqlite | after | 1.085 / 1.265 | 2.807 / 2.974 | 3.893 / 4.286 |

The two Pi rebuild-trigger filter times were 13.745 and 13.590 ms.
The drop control's trigger times were 11.328 and 9.549 ms. Mac rebuilds
took 13.418 and 10.556 ms, and the Mac drop control took 12.683 and
7.598 ms at the same step. These trigger observations include the SQL
transaction and are separate from the steady-state quantiles. The
later p50 reflects only the next 375 updates and queries in each round.

Over the complete Pi process, including seed and activation, median
CPU was 13.388 s for ordinary EMDA, 5.556 s for the drop control,
2.505 s for rebuild, and 4.065 s for SQLite. Peak RSS was 16.73 MiB for
ordinary EMDA and 17.00 MiB for the other modes. Mac whole-process
CPU was 3.358, 2.666, 2.069, and 2.836 s, respectively. Differences in
observed write medians include run-to-run storage effects. The
projection changes read execution and its maintenance.

The measured prototype builds synchronously and requires a verified
activation. Durable publication of a replacement, coordination of
multiple concurrent rebuilds, and qualification of publication under
disk-full or crash conditions remain open.

## Reproduction

Apply `rollover.patch` to revision `2f039214` and build
`cargo build --locked --release --example sql_packed_rollover`.
From the source directory use `PYTHONPATH=.` and pass the example
binary path and a work directory to the archived `measure.py`.
The archive includes verification logs, raw rounds, binary fingerprints
and the summary script. Run `python3 summarize.py .` after extraction
to regenerate the table and the threshold measurements.

[Download the prototype patch and raw evidence](raw-results.tar.gz).

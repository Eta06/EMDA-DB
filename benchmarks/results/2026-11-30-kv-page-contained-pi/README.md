# Repeat page-contained durable file writes on Pi 5 NVMe

This repeats the [Atlas file fixture](../2026-11-30-kv-page-contained-atlas/README.md)
on native Pi 5 NVMe ext4 with CPUs 0–1. Each timed group
writes record bytes and updates a separate marker inode.
Both file syncs complete before a group returns. Dense writes
consecutively. Contained skips to the next page only for a
crossing group. Page-slot starts every group on a new page.
Every mode starts with the same initialized reserves.

The 36 cases verified 205,200 records and 36 final markers
after reopening. CPU and RSS include setup and verification.
Logical span includes padding. Device sectors are whole-device
counters spanning each case. The measured group timings
exclude file setup and reopen verification.

| Records/group | Mode | p50 / p95 / p99 (µs) | Window (ms) | Records/s | CPU (ms) | Peak RSS (MiB) | Logical span (KiB) | Write sectors |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | dense | 467.74 / 511.89 / 719.87 | 280.03 | 6,428 | 30.49 | 0.53 | 196.88 | 15,008 |
| 3 | contained | 466.46 / 485.98 / 558.28 | 285.61 | 6,302 | 26.68 | 0.53 | 199.94 | 14,616 |
| 3 | page-slot | 469.96 / 533.28 / 870.96 | 285.76 | 6,299 | 30.68 | 0.53 | 2,396.33 | 14,604 |
| 16 | dense | 463.28 / 495.63 / 542.56 | 282.08 | 34,033 | 24.30 | 0.53 | 1,050.00 | 16,416 |
| 16 | contained | 458.72 / 502.93 / 574.06 | 278.61 | 34,457 | 24.57 | 0.53 | 1,199.50 | 14,612 |
| 16 | page-slot | 459.04 / 520.13 / 590.85 | 276.70 | 34,694 | 24.30 | 0.53 | 2,397.75 | 14,608 |

| Records/group | Mode vs dense | Write median wins | Completion wins | Median paired p50 delta (µs) |
| ---: | --- | ---: | ---: | ---: |
| 3 | contained | 2/6 | 2/6 | +2.47 |
| 3 | page-slot | 3/6 | 2/6 | +1.14 |
| 16 | contained | 4/6 | 4/6 | -5.30 |
| 16 | page-slot | 4/6 | 4/6 | -2.71 |

At sixteen records, contained writes reduced median observed
sectors from 16,416 to 14,612. The paired p50 improvement
was 5.30 µs with four wins in six rounds. Pooled p99 rose from
542.56 to 574.06 µs. At three records, contained writes lost
four of six paired medians. The larger median gain observed
on Atlas did not reproduce on native NVMe. The present evidence
does not justify a database format change for padding.

[Summary](summary.json) · [Raw results and source](raw-results.tar.gz)

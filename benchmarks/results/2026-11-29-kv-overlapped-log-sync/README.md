# Overlap the KV log sync with index preparation

The preallocated Store experiment starts the log worker after append,
while the commit leader prepares index updates. The leader still
validates the batch before writing the independent commit boundary,
awaits both data sync results, then publishes and acknowledges the
group. The same experimental binary supports three modes. Late starts
the log sync after writing the boundary, batch starts early only for
groups containing an atomic batch, and all starts early for every
group. Original is the published Store implementation.

## Matched Pi 5 measurements

Both matrices ran on NVMe ext4 with CPUs 0–1. EMDA used a 2 MiB
initialized reserve and an 8 MiB ceiling. Embedded SQLite ran 3.54.1
with WAL and FULL synchronization. The original rotation covered one,
three and 16 clients in mixed, batch and single-request work. It
verified 1,700,800 exact reopened key/value pairs across 375 cases.
The second rotation repeated three and 16 clients with nine mixed
rounds and 24 batch rounds, verifying 3,135,000 exact pairs across
330 cases. Each mixed client performs 1,000 writes with immediate
reads. Each batch client submits one atomic 1,000-key request.

| Workload | Clients | Mode | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Mixed | 3 | Original | 0.486 / 0.579 / 0.805 | 505.314 | 5,937 | 67.0 | 3.81 |
| Mixed | 3 | Late | 0.486 / 0.553 / 0.715 | 496.537 | 6,042 | 66.9 | 3.84 |
| Mixed | 3 | All | 0.488 / 0.595 / 0.763 | 496.639 | 6,041 | 63.7 | 3.81 |
| Mixed | 3 | SQLite | 0.496 / 1.212 / 1.559 | 2295.328 | 1,307 | 140.1 | 5.02 |
| Mixed | 16 | Original | 0.599 / 1.097 / 3.562 | 746.927 | 21,421 | 282.7 | 9.12 |
| Mixed | 16 | Late | 0.574 / 0.724 / 1.121 | 592.692 | 26,995 | 212.8 | 9.06 |
| Mixed | 16 | All | 0.570 / 0.618 / 0.757 | 582.909 | 27,449 | 207.1 | 9.05 |
| Mixed | 16 | SQLite | 0.463 / 1.143 / 1.484 | 10244.092 | 1,562 | 606.6 | 9.62 |
| Batch | 3 | Late | 3.477 / 5.371 / 6.393 | 4.181 | 717,545 | 12.1 | 4.56 |
| Batch | 3 | All | 3.382 / 5.060 / 7.620 | 3.835 | 782,322 | 12.0 | 4.55 |
| Batch | 16 | Original | 18.494 / 25.975 / 28.752 | 21.196 | 754,853 | 41.3 | 10.25 |
| Batch | 16 | Late | 18.088 / 24.351 / 34.743 | 20.772 | 770,265 | 41.6 | 10.01 |
| Batch | 16 | Batch | 16.562 / 23.502 / 31.566 | 18.975 | 843,199 | 41.8 | 10.13 |
| Batch | 16 | All | 16.192 / 20.082 / 21.723 | 18.982 | 842,908 | 41.3 | 10.16 |
| Batch | 16 | SQLite | 115.687 / 735.036 / 744.893 | 739.473 | 21,637 | 35.8 | 9.12 |

The table is the repeat rotation. Resource measurements include setup
and reopen. [All cells](summary.json) include read percentiles and the
first rotation.

Late and all isolate the timing change within one binary. At 16
mixed clients, all reduced window time 2.3% in the first rotation and
1.7% in the repeat. Write p99 fell 56.4% and 32.5%. At 16 batch
clients, the window fell about 8% in both rotations. The three-client
batch p99 moved from 4.745 to 4.419 ms in the first rotation and from
6.393 to 7.620 ms in the repeat. In the first one-client mixed cell,
all raised p99 from 0.517 to 0.853 ms.

The published control led SQLite's three-client median in both new
rotations. Earlier matches had SQLite ahead in that cell, so the
small lead remains sensitive to the run. SQLite held a 0.107 ms
median lead over all at 16 mixed clients in the repeat. The
experimental scheduling is archived pending a check of the tail
trade-offs. Redis and LMDB were measured in the
[previous matched matrix](../2026-11-29-preallocated-ready-wake/README.md),
which reports local TCP Redis separately from embedded engines.

## Fault and syscall evidence

Three separate 16-client batch traces verified 48,000 pairs. The
log data-sync syscall started before the marker write for all three
observed groups in each early mode and for zero of two in late.
Traces include one log and one boundary data sync per group and are
stored separately from timed cases.

For mode all, the fault controller separately stalled each
inode's data sync after the fixture crossed its initial capacity
and observed the other sync return. Neither run acknowledged the
write before SIGKILL. Reopening in the same boot verified 64 exact
keys per case. Injected EIO on each inode returned unknown, poisoned
the instance and let two fresh opens verify 64 exact keys each.
Physical power-loss qualification remains open.

## Reproduction

Apply the archived generator to `src` at `9e9ee0c5`, then format the
generated Rust sources with edition 2024. Build the release example
with the [pinned amalgamation](../2026-11-29-current-durable-kv/README.md).
Name the patched binary `overlap-sync-store` and the original
`scale-smoke-store`. Run the archived controllers in a disposable
Linux fixture with a `fixtures` directory and an output
`kv-overlap-sync` directory. The [raw archive](raw-results.tar.gz)
includes the source overlays, controller code, raw matrices, traces,
fault results and binary hashes.

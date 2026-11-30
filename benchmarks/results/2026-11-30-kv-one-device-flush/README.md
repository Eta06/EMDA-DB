# One explicit NVMe flush after two-file writeback on Pi 5

This synthetic diagnostic ran on the Pi's native NVMe ext4
partition with Linux 6.12.47 and CPUs 0–1. It overwrites
initialized extents in two distinct files, one for records and
one for the commit boundary. One group writes 112 bytes per
record and a 36-byte boundary.

- **Parallel file syncs** run log and boundary `fdatasync` calls
  concurrently, then wait for both.
- **Parallel writeback** waits for each file's `sync_file_range`
  writeback on its own thread, then calls `fdatasync` on the device.
- **Queued writeback** starts both ranges on the same thread,
  waits for both, then calls `fdatasync` on the device.

The runner opens the mounted partition read-only, verifies it
matches the fixture device number, and drops privileges before
the probe uses the descriptor. No raw writes or mount changes
are performed. Linux's block-device sync calls into the flush
path. Range writeback by itself excludes filesystem metadata
and drive-cache flushes. [Linux 6.12 block-device sync](https://github.com/torvalds/linux/blob/v6.12/block/fops.c#L2816)
· [Linux range-writeback manual](https://man7.org/linux/man-pages/man2/sync_file_range.2.html)

Nine rotated rounds at each group size, 700 operations per case.
All **54 timing cases** reopened and verified **359,100 records
and 54 final boundaries** byte-for-byte. CPU and RSS cover
setup through verification. Paired changes compare each
experimental mode with the parallel file syncs in the same round.

| Records/group | Mode | p50 / p95 / p99 (µs) | Groups/s | CPU (ms) | Peak RSS (MiB) | Paired p50 change (µs) | Wins |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | Parallel file syncs | 463.46 / 484.63 / 561.87 | 2,098 | 23.41 | 12.16 | — | — |
| 3 | Parallel writeback | 449.06 / 466.46 / 510.26 | 2,183 | 20.77 | 12.16 | -12.56 | 9/9 |
| 3 | Queued writeback | 443.91 / 464.81 / 507.26 | 2,227 | 14.84 | 12.16 | -22.13 | 9/9 |
| 16 | Parallel file syncs | 468.09 / 497.96 / 554.70 | 2,124 | 28.07 | 13.66 | — | — |
| 16 | Parallel writeback | 457.33 / 478.52 / 545.04 | 2,155 | 25.33 | 13.16 | -11.28 | 7/9 |
| 16 | Queued writeback | 446.02 / 472.65 / 540.04 | 2,196 | 18.59 | 13.66 | -18.00 | 9/9 |

An independent 18-case run verified 119,700 more records and
18 boundaries, sampling the whole-device completed-flush
counter around each case. The median was 1,402 with parallel
file syncs and 702 with each device-flush mode at both group
sizes. Two initialization syncs are included per case. One
control registered two additional flushes, consistent with the
counter covering other device activity.
[Linux block counters](https://docs.kernel.org/admin-guide/iostats.html)

Queued writeback reduced the paired median by 22.13 µs at
three records and 18.00 µs at sixteen. The sixteen-record
gain is smaller than the 102.39 µs sync reduction estimated
in the [packed engine phase trace](../2026-11-30-kv-packed-phase-trace/README.md)
with the rest of the request held fixed. The comparison
measures a diagnostic with already initialized files. It
does not establish the same semantics for file growth,
filesystem metadata, error attribution or power loss. Passing
a raw partition descriptor to the experiment also does not
fit the engine's ordinary project isolation model. The engine
retains its independent file syncs.

[Timing summary](summary.json) · [Device counters](counters-summary.json)
· [Raw measurements and replay scripts](raw-results.tar.gz)

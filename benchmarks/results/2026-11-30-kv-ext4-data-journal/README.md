# Durable KV ext4 data journal trial

This ARM64 Lima guest experiment has two parts. The interruption replay used
private loop devices with device-mapper log-writes and captured flush boundaries.
The timing trial used fresh 32 MiB ext4 loop images with direct I/O on the
loop backing and a guest ext4 backing directory on virtio. Both ext4 modes ran
with the same kernels, binaries and CPU affinity. These measurements apply to
that nested storage stack. The native Raspberry Pi NVMe measurements are in
the [matched Pi comparison](../2026-11-30-kv-pi-inline-queue-matched/README.md).

## Interrupted parallel synchronization

Each case started with 80 acknowledged writes. The next write had reached one
synchronization channel while the other was held. The readback verified exact
keys and values. The acknowledged-prefix digest also matched across each
case's two images.

| ext4 mode | Held sync | Dispatch variants | At acknowledgement | At interrupted cut |
| --- | --- | --- | ---: | --- |
| ordered | Record log | Late and all | 80 each | Open rejected both |
| ordered | Boundary | Late and all | 80 each | 81 exact each |
| journal | Record log | Late and all | 80 each | 81 exact each |
| journal | Boundary | Late and all | 80 each | 81 exact each |

The extra record in the recovered cut had no acknowledgement before the
cut. The data journal recovered that record in both dispatch variants of the
cut that had previously refused open. The trial exercised eight cases and
verified 1,126 exact key-value pairs across successfully opened images.
This is software replay of specified cuts. Physical recovery and other
interruption points remain unverified for this filesystem configuration.
[ext4 journal documentation](https://docs.kernel.org/filesystems/ext4/journal.html) ·
[Replay tooling and original block test](../2026-11-29-kv-preallocated-block-replay/README.md)

## Latency and resources

Three rotations per cell, 1,000 writes and immediate reads per client,
64-byte values. Embedded EMDA uses the experimental inline-pending
preallocated Store and waits for both independent syncs. Embedded SQLite
3.54.1 uses a WAL with `synchronous=FULL` and a 15-second busy timeout.
All 24 cases reopened to verify 228,000 exact pairs. The archive includes
the mounts, binary digests, process CPU, individual samples and verification.

| Clients | Mode | Engine | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | ordered | emda | 231.38 / 320.00 / 424.08 | 0.88 / 1.42 / 2.21 | 229.68 | 13,062 | 0.049 | 11.01 |
| 3 | journal | emda | 378.71 / 428.63 / 544.75 | 0.96 / 1.42 / 1.67 | 382.41 | 7,845 | 0.054 | 11.00 |
| 3 | ordered | sqlite | 80.08 / 351.46 / 464.00 | 1.75 / 2.17 / 2.75 | 548.11 | 5,473 | 0.053 | 10.30 |
| 3 | journal | sqlite | 236.75 / 371.38 / 484.29 | 1.83 / 2.12 / 2.33 | 902.07 | 3,326 | 0.073 | 10.31 |
| 16 | ordered | emda | 282.13 / 346.83 / 430.71 | 0.50 / 1.46 / 1.79 | 286.88 | 55,773 | 0.108 | 19.23 |
| 16 | journal | emda | 434.38 / 497.54 / 588.29 | 0.54 / 1.62 / 2.04 | 438.45 | 36,492 | 0.118 | 18.29 |
| 16 | ordered | sqlite | 86.00 / 313.71 / 434.88 | 1.79 / 2.33 / 2.96 | 3101.89 | 5,158 | 0.277 | 21.27 |
| 16 | journal | sqlite | 251.96 / 382.08 / 546.21 | 1.83 / 2.17 / 2.83 | 4979.26 | 3,213 | 0.376 | 19.84 |

The journal raised EMDA's pooled write median by 63.7% at three clients
and 54.0% at sixteen. SQLite still had the lower write median in both
modes. EMDA finished the full workload sooner under both modes. This
configuration remains a recovery experiment and does not enter the
native competitive tally.

[Summary](summary.json) · [Raw results](raw-results.tar.gz)

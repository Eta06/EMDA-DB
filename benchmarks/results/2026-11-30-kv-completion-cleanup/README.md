# Durable KV completion cleanup on Raspberry Pi 5

The embedded preallocated Store used NVMe ext4 and CPUs 0–1. The control
is the prior production-path benchmark binary. The four experimental modes
share one binary from the inline-pending prototype and differ only in runtime
flags. Each mixed cell rotates all builds through seven rounds of 1,000 writes
and immediate reads per client. Each batch cell rotates three rounds of 64
atomic 1,000-key writes per client. Both independent file syncs remain required
for successful acknowledgement.

- `current` keeps the prototype's existing completion path.
- `leader` checks whether its own request was published after a successful
  flush and skips the subsequent coordinator lock if it was.
- `retire` moves destruction of the completed batch's buffers outside the
  coordinator lock, after publication and notification.
- `both` enables both changes.

All 120 cases reopened and checked 16,060,000 exact key-value pairs.
The focused backlog regression ran with the flags off and on. It verifies
that a live elected writer behind 65 unowned requests waits until its own
request is published, beyond the 64-request group limit. The harness,
individual samples, source patch and test logs are in the raw archive.

The buffer-destruction change reduced sixteen-client mixed write p50 in six
of seven rounds against the same-binary current mode and completed every
round sooner. Its pooled read p95 rose from 5.11 to 19.41 µs. Enabling both
changes also increased read p95 and lowered batch peak RSS while increasing
batch write p50. The leader change alone did not show a consistent advantage
across the matrix. These diagnostics remain experimental. The SQLite
comparison was measured in a separate matched run and no competitive gap
is closed by this trial.

[Summary and paired counts](summary.json) · [Raw results](raw-results.tar.gz) ·
[Matched Pi comparison](../2026-11-30-kv-pi-inline-queue-matched/README.md)

| Workload | Clients | Build | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| mixed | 1 | control | 0.476 / 0.505 / 0.565 | 1.39 / 2.17 / 3.30 | 480.49 | 2,081 | 0.040 | 3.00 |
| mixed | 1 | current | 0.472 / 0.501 / 0.584 | 1.41 / 2.20 / 4.22 | 490.33 | 2,039 | 0.038 | 3.00 |
| mixed | 1 | leader | 0.480 / 0.532 / 0.667 | 1.41 / 3.28 / 10.44 | 492.94 | 2,029 | 0.042 | 3.00 |
| mixed | 1 | retire | 0.478 / 0.500 / 0.514 | 1.41 / 2.20 / 2.94 | 486.90 | 2,054 | 0.038 | 3.00 |
| mixed | 1 | both | 0.477 / 0.500 / 0.511 | 1.41 / 2.35 / 3.39 | 482.41 | 2,073 | 0.038 | 3.00 |
| mixed | 3 | control | 0.485 / 0.508 / 0.543 | 1.50 / 2.33 / 2.74 | 493.15 | 6,083 | 0.065 | 3.50 |
| mixed | 3 | current | 0.489 / 0.512 / 0.577 | 1.46 / 2.33 / 2.91 | 501.99 | 5,976 | 0.066 | 3.52 |
| mixed | 3 | leader | 0.491 / 0.516 / 0.568 | 1.44 / 2.26 / 3.80 | 504.15 | 5,951 | 0.064 | 3.50 |
| mixed | 3 | retire | 0.486 / 0.508 / 0.592 | 1.46 / 1.76 / 3.07 | 501.48 | 5,982 | 0.065 | 3.53 |
| mixed | 3 | both | 0.483 / 0.512 / 0.550 | 1.48 / 1.85 / 2.94 | 491.62 | 6,102 | 0.065 | 3.52 |
| mixed | 16 | control | 0.555 / 0.624 / 0.685 | 1.35 / 10.67 / 34.22 | 565.18 | 28,310 | 0.193 | 7.61 |
| mixed | 16 | current | 0.561 / 0.635 / 0.703 | 1.35 / 5.11 / 33.98 | 571.39 | 28,002 | 0.189 | 7.12 |
| mixed | 16 | leader | 0.559 / 0.633 / 0.693 | 1.43 / 13.69 / 36.11 | 569.38 | 28,101 | 0.190 | 6.67 |
| mixed | 16 | retire | 0.553 / 0.612 / 0.659 | 1.39 / 19.41 / 37.91 | 562.91 | 28,424 | 0.188 | 7.12 |
| mixed | 16 | both | 0.552 / 0.612 / 0.685 | 1.35 / 19.57 / 40.43 | 567.98 | 28,170 | 0.185 | 6.80 |
| batch-1m | 16 | control | 24.188 / 28.541 / 32.742 | — | 1,538.07 | 665,771 | 2.757 | 110.11 |
| batch-1m | 16 | current | 24.039 / 27.756 / 34.465 | — | 1,521.08 | 673,205 | 2.741 | 116.97 |
| batch-1m | 16 | leader | 24.068 / 27.780 / 30.133 | — | 1,528.20 | 670,070 | 2.774 | 111.61 |
| batch-1m | 16 | retire | 24.024 / 27.620 / 30.108 | — | 1,517.04 | 675,000 | 2.754 | 110.23 |
| batch-1m | 16 | both | 24.601 / 29.088 / 31.316 | — | 1,521.02 | 673,233 | 2.780 | 102.59 |

| Workload | Clients | Build | Control | Write p50 wins | Write p99 wins | Wall wins | Peak RSS wins |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| mixed | 1 | current | control | 6/7 | 3/7 | 4/7 | 1/7 |
| mixed | 1 | leader | control | 3/7 | 3/7 | 2/7 | 1/7 |
| mixed | 1 | retire | control | 3/7 | 4/7 | 3/7 | 1/7 |
| mixed | 1 | both | control | 4/7 | 4/7 | 5/7 | 2/7 |
| mixed | 1 | leader | current | 2/7 | 3/7 | 3/7 | 1/7 |
| mixed | 1 | retire | current | 2/7 | 6/7 | 4/7 | 1/7 |
| mixed | 1 | both | current | 1/7 | 4/7 | 3/7 | 2/7 |
| mixed | 3 | current | control | 3/7 | 2/7 | 3/7 | 1/7 |
| mixed | 3 | leader | control | 1/7 | 4/7 | 1/7 | 2/7 |
| mixed | 3 | retire | control | 3/7 | 3/7 | 3/7 | 1/7 |
| mixed | 3 | both | control | 5/7 | 4/7 | 5/7 | 0/7 |
| mixed | 3 | leader | current | 3/7 | 4/7 | 2/7 | 2/7 |
| mixed | 3 | retire | current | 4/7 | 4/7 | 5/7 | 1/7 |
| mixed | 3 | both | current | 4/7 | 6/7 | 5/7 | 1/7 |
| mixed | 16 | current | control | 3/7 | 3/7 | 3/7 | 4/7 |
| mixed | 16 | leader | control | 3/7 | 4/7 | 3/7 | 5/7 |
| mixed | 16 | retire | control | 4/7 | 3/7 | 3/7 | 4/7 |
| mixed | 16 | both | control | 5/7 | 5/7 | 4/7 | 5/7 |
| mixed | 16 | leader | current | 4/7 | 4/7 | 3/7 | 5/7 |
| mixed | 16 | retire | current | 6/7 | 5/7 | 7/7 | 4/7 |
| mixed | 16 | both | current | 6/7 | 4/7 | 6/7 | 5/7 |
| batch-1m | 16 | current | control | 3/3 | 2/3 | 2/3 | 1/3 |
| batch-1m | 16 | leader | control | 2/3 | 2/3 | 3/3 | 1/3 |
| batch-1m | 16 | retire | control | 2/3 | 2/3 | 3/3 | 1/3 |
| batch-1m | 16 | both | control | 1/3 | 2/3 | 2/3 | 3/3 |
| batch-1m | 16 | leader | current | 1/3 | 1/3 | 1/3 | 3/3 |
| batch-1m | 16 | retire | current | 2/3 | 2/3 | 2/3 | 3/3 |
| batch-1m | 16 | both | current | 1/3 | 1/3 | 1/3 | 3/3 |

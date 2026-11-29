# Adaptive collection deadlines for durable KV groups

This AtlasServer experiment varies the wait only when the preallocated
coordinator expects at least four small writes in the next group.
The fixed variants request 45 or 65 µs with 1 ns thread timer slack.
The adaptive variant learns from the previous completed group.
It adds 10 µs to the observed collection time, bounds the next
wait to 20–75 µs, and returns to 75 µs when a group misses its
deadline. Each wait scope restores the caller's prior slack.
Append order, both file syncs, and the publication gate stay in force.

The embedded fixture pins clients to CPUs 0–1 on x86-64 Linux ext4
virtio storage. Each client writes and immediately reads 1,000
keys. The five variants rotate over five rounds at three and
eight clients and ten rounds at sixteen. All 100 cases verified
1,075,000 exact reopened key/value pairs. CPU and RSS cover the
whole process, including verification.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | current | 536.1 / 743.8 / 944.6 | 3.1 / 6.8 / 14.4 | 570.71 | 5,257 | 0.143 | 4.41 |
| 3 | default | 497.6 / 647.0 / 808.9 | 2.9 / 6.4 / 11.7 | 533.39 | 5,624 | 0.131 | 4.41 |
| 3 | 45 | 510.7 / 678.3 / 830.5 | 3.0 / 6.7 / 14.0 | 551.95 | 5,435 | 0.149 | 4.36 |
| 3 | 65 | 539.6 / 731.6 / 981.5 | 3.4 / 7.1 / 14.2 | 583.01 | 5,146 | 0.148 | 4.37 |
| 3 | adaptive | 518.2 / 705.1 / 932.6 | 3.2 / 6.8 / 13.0 | 527.81 | 5,684 | 0.132 | 4.41 |
| 8 | current | 595.8 / 867.0 / 1278.1 | 1.6 / 6.6 / 19.6 | 641.08 | 12,479 | 0.227 | 6.34 |
| 8 | default | 568.4 / 856.1 / 1323.0 | 1.6 / 6.5 / 17.6 | 571.15 | 14,007 | 0.206 | 6.36 |
| 8 | 45 | 607.8 / 984.1 / 1600.0 | 1.7 / 7.4 / 20.9 | 624.66 | 12,807 | 0.226 | 6.20 |
| 8 | 65 | 582.2 / 774.0 / 1154.8 | 1.6 / 6.5 / 18.2 | 591.36 | 13,528 | 0.214 | 6.28 |
| 8 | adaptive | 583.3 / 797.0 / 1307.6 | 1.5 / 6.4 / 17.3 | 601.05 | 13,310 | 0.222 | 6.33 |
| 16 | current | 635.8 / 1248.8 / 1513.1 | 1.4 / 6.0 / 21.1 | 702.90 | 22,763 | 0.351 | 9.57 |
| 16 | default | 653.0 / 1276.6 / 1586.4 | 1.4 / 6.1 / 21.3 | 720.84 | 22,196 | 0.349 | 9.55 |
| 16 | 45 | 660.8 / 1381.2 / 1658.3 | 1.6 / 6.7 / 22.5 | 771.07 | 20,750 | 0.380 | 9.57 |
| 16 | 65 | 646.7 / 1307.4 / 1573.3 | 1.4 / 6.3 / 21.7 | 734.61 | 21,780 | 0.360 | 9.56 |
| 16 | adaptive | 629.0 / 1247.9 / 1495.6 | 1.4 / 6.1 / 21.4 | 701.09 | 22,822 | 0.344 | 9.59 |


At sixteen clients the adaptive mode won seven of ten paired
rounds on each of p50, p99 and completion against the same binary
with default scheduling. It won five of ten on each measure against
the original executable. The three- and eight-client results varied,
and the eight-client completion window increased relative to the
same-binary control. The evidence is insufficient for an engine
change.

The prototype passed 19 storage and transaction tests with adaptive
mode enabled. The separate syscall trace observed 244 set/restore
pairs at sixteen clients and zero in the default and three-client
controls. The three traced reopens verified another 4,480 pairs.
These traces are outside the timing matrix.

[Summary](summary.json) includes paired wins and extra percentiles.
The [raw archive](raw-results.tar.gz) contains samples, the generated
source recipe, executable fingerprints and traces.

# CPU affinity and sixteen-client durable KV on Atlas

This diagnostic repeats sixteen-client writes with immediate reads
on Atlas x86-64 ext4 virtio storage. Both embedded engines shared
the same set of one, two, or four logical CPUs for each paired
comparison. The two executables are byte-identical to the
[earlier matched run](../2026-11-30-kv-one-inode-atlas/README.md).
One-inode EMDA retains its synchronization gate. SQLite 3.54.1
uses WAL/FULL and a 15-second busy timeout.

Seven rotated rounds replicated each affinity. Each case wrote
1,000 distinct 64-byte values per client and verified all reopened
pairs. All 42 cases reopened and verified 672,000 pairs. This is
an embedded-only affinity comparison. The pinned mixed-transport
Redis and LMDB outcomes remain in the earlier report.

| Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Wall (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| emda-1 | 582.92 / 843.66 / 1293.69 | 1.16 / 3.80 / 8.97 | 629.17 | 25,430 | 0.299 | 7.87 |
| sqlite-1 | 419.97 / 1281.87 / 2003.90 | 8.70 / 14.97 / 30.97 | 10,099.10 | 1,584 | 1.405 | 10.91 |
| emda-2 | 601.12 / 1217.95 / 1617.08 | 1.56 / 6.27 / 23.64 | 669.17 | 23,910 | 0.350 | 8.05 |
| sqlite-2 | 406.57 / 1207.99 / 1881.61 | 8.51 / 13.41 / 30.01 | 9,679.52 | 1,653 | 1.319 | 10.88 |
| emda-4 | 596.16 / 1216.24 / 1687.35 | 2.03 / 7.79 / 27.50 | 674.95 | 23,705 | 0.418 | 8.09 |
| sqlite-4 | 399.80 / 1281.68 / 2675.79 | 8.65 / 14.50 / 31.64 | 9,634.49 | 1,661 | 1.442 | 10.60 |

| Mode | Reference | Write p50 wins | Write p99 wins | Completion wins |
| --- | --- | ---: | ---: | ---: |
| emda-1 | sqlite-1 | 0/7 | 7/7 | 7/7 |
| emda-2 | sqlite-2 | 0/7 | 5/7 | 7/7 |
| emda-4 | sqlite-4 | 0/7 | 7/7 | 7/7 |
| emda-1 | emda-2 | 4/7 | 7/7 | 7/7 |
| emda-4 | emda-2 | 3/7 | 4/7 | 3/7 |
| sqlite-1 | sqlite-2 | 1/7 | 3/7 | 1/7 |
| sqlite-4 | sqlite-2 | 6/7 | 2/7 | 3/7 |

SQLite had the lower write median in every paired round at each
affinity. EMDA finished first in every paired round. EMDA's pooled
write median changed from 601.12 µs with two CPUs to 596.17 µs with
four and 582.92 µs with one. Expanding the CPU set alone did not
close the median gap. These measurements do not separate storage
scheduling from thread migration inside the VM.

[Summary and paired differences](summary.json) · [Raw samples](raw-results.tar.gz)

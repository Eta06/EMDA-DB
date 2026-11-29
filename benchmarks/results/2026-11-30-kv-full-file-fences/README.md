# Full file sync for the independent KV log and boundary

This AtlasServer experiment retains both durability barriers and
varies their sync calls. The probe controls replace the log's
data sync, the boundary's data sync, or both with a full file
sync. The data control loads the same probe and calls the original
data sync on both files. The unprobed control uses the same engine
binary. Neither the files nor the publication protocol change.

Embedded clients ran on CPUs 0–1 on x86-64 ext4 virtio storage.
Each client wrote and immediately read 1,000 keys. Five rounds
rotated the five variants at one, three and sixteen clients.
All 75 cases verified 500,000 exact pairs after reopening. Peak
RSS and CPU cover setup through verification.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | control | 483.4 / 661.0 / 955.1 | 3.9 / 11.8 / 17.0 | 537.91 | 1,859 | 0.088 | 3.73 |
| 1 | data | 493.5 / 666.9 / 844.8 | 3.9 / 10.4 / 16.8 | 511.21 | 1,956 | 0.099 | 3.71 |
| 1 | log | 493.3 / 1041.0 / 1366.3 | 3.8 / 13.2 / 23.2 | 545.07 | 1,835 | 0.102 | 3.77 |
| 1 | boundary | 500.8 / 1047.1 / 1413.0 | 3.9 / 11.9 / 18.1 | 591.30 | 1,691 | 0.100 | 3.68 |
| 1 | both | 500.6 / 1047.8 / 1356.8 | 3.9 / 14.1 / 21.3 | 560.23 | 1,785 | 0.120 | 3.64 |
| 3 | control | 535.8 / 852.3 / 1289.9 | 3.4 / 7.6 / 16.7 | 564.82 | 5,311 | 0.148 | 4.39 |
| 3 | data | 557.6 / 761.3 / 1031.2 | 3.6 / 7.2 / 12.8 | 577.67 | 5,193 | 0.164 | 4.42 |
| 3 | log | 584.7 / 1247.8 / 1567.1 | 3.8 / 9.5 / 18.2 | 675.11 | 4,444 | 0.175 | 4.42 |
| 3 | boundary | 616.6 / 1325.6 / 1875.8 | 4.0 / 10.7 / 20.6 | 727.18 | 4,126 | 0.180 | 4.45 |
| 3 | both | 620.0 / 1257.4 / 1585.8 | 4.1 / 9.8 / 19.0 | 682.16 | 4,398 | 0.171 | 4.46 |
| 16 | control | 655.9 / 1304.8 / 1527.5 | 1.5 / 6.2 / 21.2 | 748.03 | 21,390 | 0.372 | 9.63 |
| 16 | data | 674.7 / 1355.5 / 1670.5 | 1.5 / 6.5 / 22.0 | 783.21 | 20,429 | 0.400 | 9.49 |
| 16 | log | 695.4 / 1626.0 / 2160.7 | 1.4 / 6.3 / 19.5 | 832.41 | 19,221 | 0.385 | 9.67 |
| 16 | boundary | 698.3 / 1663.9 / 2213.4 | 1.5 / 7.3 / 23.6 | 820.65 | 19,497 | 0.383 | 9.55 |
| 16 | both | 686.5 / 1503.9 / 1970.9 | 1.4 / 6.3 / 20.3 | 809.94 | 19,755 | 0.380 | 9.61 |


All three full-sync policies raised the write median and p99 at
three and sixteen clients against the wrapped data-sync control.
The two-full-sync mode was the closest of those alternatives
at sixteen clients, with p50 rising from 0.675 to 0.687 ms and
p99 rising from 1.671 to 1.971 ms. The existing data-sync policy
stays in force.

Four separate traces confirmed exactly 128 commit syncs on each
file per run, plus one setup full sync per file. The trace variants
used the expected syscall for each fence. Reopening the traced
fixtures verified another 512 pairs.

[Summary](summary.json) includes paired comparisons and extreme
percentiles. The [raw archive](raw-results.tar.gz) contains all
measurements, the probe, and the verification traces.

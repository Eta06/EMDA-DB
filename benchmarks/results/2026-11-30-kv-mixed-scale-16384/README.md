# Durable KV mixed scaling through 262,144 keys

This matrix ran on Raspberry Pi 5 NVMe ext4 with the embedded EMDA,
SQLite and LMDB processes on CPUs 0–1. Both EMDA binaries used the
preallocated format and waited for the log and independent boundary.
SQLite 3.54.1 used WAL/FULL and LMDB 1.0.2 synchronized data and
metadata. Redis 8.12.0 used loopback TCP and AOF with
`appendfsync=always`. Its server ran on CPUs 2–3. Each client wrote
16,384 keys with immediate readback. Process CPU and RSS cover setup
through verification. The Redis server CPU covers its timed window.

The first attempt reached the 900-second external case timeout
during the first 16-client SQLite run. The retry reused the ten
verified three-client cases and their raw request samples.
It resumed from the eleventh case with the same fingerprints,
affinity and durability settings. Only the external case timeout
changed to 3,600 seconds. SQLite's 900-second lock wait stayed in
the timed requests. The supplied verifier checks the original
report hash, case prefix, all sample dimensions and exact reopen
counts.

## Mixed with 16,384 requests per client

20 cases verified 3,112,960 exact key/value pairs after reopening.

| Clients | Keys per case | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 49,152 | EMDA control | 1.791 / 2.161 / 5.194 | 29.425 | 1,670 | 1.467 | 14.49 | — |
| 3 | 49,152 | EMDA candidate | 1.810 / 2.149 / 5.857 | 33.633 | 1,461 | 1.415 | 13.51 | — |
| 3 | 49,152 | SQLite | 1.941 / 3.937 / 7.189 | 121.361 | 405 | 2.252 | 7.73 | — |
| 3 | 49,152 | LMDB | 11.207 / 44.458 / 84.205 | 235.932 | 208 | 5.629 | 28.22 | — |
| 3 | 49,152 | Redis TCP client | 6.736 / 10.918 / 39.758 | 180.722 | 272 | 13.324 | 38.20 | 4.624 / 31.05 |
| 16 | 262,144 | EMDA control | 1.812 / 2.328 / 5.580 | 26.119 | 10,037 | 4.326 | 73.46 | — |
| 16 | 262,144 | EMDA candidate | 1.856 / 2.255 / 5.443 | 29.918 | 8,762 | 4.224 | 76.93 | — |
| 16 | 262,144 | SQLite | 1.689 / 4.162 / 35.230 | 677.668 | 387 | 13.116 | 17.37 | — |
| 16 | 262,144 | LMDB | 57.827 / 247.858 / 454.437 | 1175.765 | 223 | 32.619 | 81.06 | — |
| 16 | 262,144 | Redis TCP client | 7.909 / 18.373 / 40.609 | 310.659 | 844 | 81.878 | 58.10 | 13.893 / 56.77 |

At sixteen clients, EMDA control had the lowest median completion
window. SQLite had the lowest pooled write median.
The candidate completed in 29.918 s with
8,762 keys/s versus 10,037 for the control.
It lowered write p99 from 5.580 to 5.443 ms and used 3.47 MiB
more peak memory. At three clients the candidate took longer
to finish in both paired rounds. The two SQLite windows at sixteen
clients differed by more than sevenfold, with the same reported
lock wait and durability settings.

| 16-client engine | Round 1 window (s) | Round 2 window (s) | Round 1 write p50 (ms) | Round 2 write p50 (ms) |
| --- | ---: | ---: | ---: | ---: |
| EMDA control | 13.646 | 38.592 | 0.592 | 1.945 |
| EMDA candidate | 29.467 | 30.368 | 1.859 | 1.853 |
| SQLite | 156.435 | 1198.901 | 0.463 | 3.732 |
| LMDB | 1007.966 | 1343.564 | 35.952 | 60.602 |
| Redis TCP client | 325.090 | 296.228 | 7.932 | 7.886 |

This is the larger continuation of the
[4,096-request mixed run](../2026-11-30-kv-mixed-scale-4096/README.md).
The [1,000-request matched matrix](../2026-11-29-kv-selective-matched/README.md)
defines the original latency targets. The large fixture adds scope
for assessing sustained throughput and resource use.

[Summary](summary.json) includes the full read percentiles and
fingerprints. The [raw archive](raw-results.tar.gz) contains both
reports, case samples, observed host context and resume commands.

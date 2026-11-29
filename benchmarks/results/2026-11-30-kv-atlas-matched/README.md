# Matched durable KV on Linux x86

The fixture ran on the x86-64 AtlasServer VM with Linux 6.12.118 and
ext4 on a virtio disk. Each client durably writes and immediately
reads back 1,000 distinct keys. Embedded EMDA, SQLite and LMDB ran
on CPUs 0–1. Redis used loopback TCP with the server on CPUs 2–3.
Versions and settings were SQLite 3.54.1 with WAL/FULL, LMDB 1.0.2
with synchronous data and metadata, and Redis 8.12.0 with AOF and
`appendfsync=always`. The SQLite lock wait was 15 seconds.

The EMDA builds match the control and experimental boxed index in
the [scale report](../2026-11-30-kv-x86-index-scale/README.md). Their
preallocated Store waits for both the data file and the independent
commit boundary before acknowledgement. The matrix rotated all five
variants for five rounds at each client count. All 75 cases verified
500,000 exact key/value pairs after reopening or restarting Redis.
CPU and peak RSS cover process setup through verification. Redis
server CPU covers its timed window, and its memory is reported separately.

| Clients | Build | Write p50 / p95 / p99 (ms) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA control | 0.397 / 0.519 / 0.606 | 411.78 | 2,428 | 0.066 | 3.68 | — |
| 1 | EMDA boxed | 0.411 / 0.571 / 0.720 | 418.42 | 2,390 | 0.068 | 3.55 | — |
| 1 | SQLite | 0.754 / 1.074 / 1.405 | 703.15 | 1,422 | 0.075 | 4.95 | — |
| 1 | LMDB | 0.619 / 0.904 / 1.420 | 660.46 | 1,514 | 0.173 | 20.11 | — |
| 1 | Redis TCP | 1.042 / 1.416 / 1.993 | 1322.21 | 756 | 0.787 | 34.07 | 0.161 / 29.89 |
| 3 | EMDA control | 0.444 / 0.562 / 0.654 | 452.68 | 6,627 | 0.112 | 4.43 | — |
| 3 | EMDA boxed | 0.461 / 1.093 / 2.047 | 493.13 | 6,084 | 0.126 | 4.28 | — |
| 3 | SQLite | 0.308 / 0.811 / 0.982 | 1351.97 | 2,219 | 0.167 | 5.66 | — |
| 3 | LMDB | 0.641 / 3.583 / 17.644 | 1909.10 | 1,571 | 0.344 | 20.51 | — |
| 3 | Redis TCP | 1.545 / 2.177 / 2.652 | 2417.35 | 1,241 | 1.291 | 35.36 | 0.326 / 30.17 |
| 16 | EMDA control | 0.668 / 1.348 / 1.628 | 749.18 | 21,357 | 0.376 | 9.48 | — |
| 16 | EMDA boxed | 0.681 / 1.392 / 1.749 | 775.09 | 20,643 | 0.385 | 8.60 | — |
| 16 | SQLite | 0.359 / 0.975 / 1.311 | 7835.44 | 2,042 | 1.129 | 10.86 | — |
| 16 | LMDB | 0.847 / 51.872 / 141.481 | 12274.61 | 1,304 | 2.092 | 26.64 | — |
| 16 | Redis TCP | 2.311 / 3.880 / 5.243 | 4892.66 | 3,270 | 6.082 | 44.17 | 0.854 / 31.08 |

Both EMDA builds finished before the three competitors in every
paired round. Both had the fastest single-client write median in
all five rounds. SQLite led the write median in all five rounds at
three clients and sixteen clients. The original four target outcomes
thus repeated on this host. Relative to the EMDA control, the boxed
index raised the pooled median and p99 at both concurrent counts.
This comparison measures the VM independently of Pi 5 NVMe.

[Summary](summary.json) includes read percentiles and paired wins.
The [raw archive](raw-results.tar.gz) carries the complete driver
output, binary hashes, version checks, and pinned setup commands.

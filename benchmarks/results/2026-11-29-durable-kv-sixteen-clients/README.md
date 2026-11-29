# Durable key-value writes through sixteen clients

The Raspberry Pi 5 used Linux 6.12, NVMe ext4, and private fixtures.
The engine revision was `9c92c1c2`. Every client wrote its own range
of 8-byte keys with 64-byte values. The matrix used 1, 3, 8, and 16
clients. Each client made one write, 1,000 separate durable writes,
or one atomic write of 1,000 keys. Three rounds rotated engine order.
Every run reopened or restarted and checked the complete keyset.

EMDA ran as an ordinary embedded store. SQLite used WAL and
`synchronous=FULL`. LMDB enabled data and metadata synchronization.
Redis used AOF with `appendfsync=always` and kept sync enabled during
rewrites. Its batch used one `MSET`. Embedded engines and clients ran
on CPUs 0–1. The Redis server used CPUs 2–3. Redis timings include a
local TCP round trip and Python client overhead. LMDB uses its Python
binding. The archive retains the observed engine and binding versions.

The request medians and tails pool samples from three runs. Wall time
covers all clients in the timed write window and is the median of the
three runs. The two metrics answer different questions when clients
contend for a writer.

SQLite reported version 3.49.1. Redis reported 8.12.0 and used
redis-py 6.4.0. LMDB reported 0.9.36 through binding 3.0.0.
All 144 runs passed and jointly verified 672,336 reopened keys.

## Request latency

Each cell gives pooled p50 / p95 in milliseconds.

| Clients | Requests per client | EMDA | SQLite | LMDB | Redis |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | One write | 1.112 / 1.116 | 1.231 / 1.241 | 3.752 / 6.426 | 1.856 / 4.173 |
| 1 | 1,000 separate writes | 1.049 / 1.132 | 1.093 / 1.205 | 1.005 / 1.048 | 1.227 / 1.591 |
| 1 | One 1,000-key atomic batch | 2.194 / 2.241 | 2.355 / 2.483 | 2.815 / 2.857 | 5.215 / 5.392 |
| 3 | One write | 2.025 / 2.240 | 4.200 / 9.380 | 3.434 / 5.204 | 3.665 / 5.642 |
| 3 | 1,000 separate writes | 1.991 / 2.230 | 0.475 / 1.179 | 1.036 / 7.209 | 2.234 / 2.697 |
| 3 | One 1,000-key atomic batch | 4.799 / 5.414 | 5.553 / 11.871 | 5.546 / 8.650 | 11.341 / 16.460 |
| 8 | One write | 2.224 / 2.337 | 19.475 / 104.600 | 8.157 / 13.111 | 3.039 / 4.246 |
| 8 | 1,000 separate writes | 2.123 / 2.376 | 0.462 / 1.149 | 1.034 / 29.766 | 2.372 / 3.273 |
| 8 | One 1,000-key atomic batch | 10.157 / 10.540 | 30.841 / 111.494 | 12.718 / 20.689 | 29.207 / 33.433 |
| 16 | One write | 2.265 / 2.399 | 117.582 / 730.981 | 11.492 / 18.374 | 3.572 / 7.748 |
| 16 | 1,000 separate writes | 2.188 / 2.364 | 0.465 / 1.135 | 1.037 / 67.063 | 2.661 / 5.267 |
| 16 | One 1,000-key atomic batch | 18.535 / 21.365 | 110.199 / 645.997 | 24.191 / 44.502 | 39.344 / 54.253 |

## Time for all clients to finish

Median write-window wall time in milliseconds.

| Clients | Requests per client | EMDA | SQLite | LMDB | Redis |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | One write | 1.145 | 1.301 | 3.840 | 1.918 |
| 1 | 1,000 separate writes | 1,075.985 | 991.533 | 1,027.961 | 1,275.498 |
| 1 | One 1,000-key atomic batch | 2.232 | 2.417 | 2.916 | 5.327 |
| 3 | One write | 2.169 | 9.373 | 5.196 | 5.647 |
| 3 | 1,000 separate writes | 1,855.141 | 2,211.337 | 3,097.506 | 2,296.495 |
| 3 | One 1,000-key atomic batch | 5.397 | 11.837 | 8.374 | 15.970 |
| 8 | One write | 2.316 | 104.759 | 11.191 | 3.604 |
| 8 | 1,000 separate writes | 2,103.649 | 5,213.511 | 8,315.613 | 2,525.457 |
| 8 | One 1,000-key atomic batch | 10.700 | 112.665 | 21.797 | 36.521 |
| 16 | One write | 2.513 | 731.780 | 18.836 | 4.563 |
| 16 | 1,000 separate writes | 2,159.302 | 10,103.351 | 16,729.057 | 2,970.880 |
| 16 | One 1,000-key atomic batch | 21.663 | 736.953 | 43.168 | 58.584 |

EMDA finished all three 16-client write workloads first in this
matrix. In the separate-write case, EMDA completed 16,000 writes
in 2.16 s, followed by Redis at 2.97 s. SQLite led the median
per-request latency at 0.465 ms. It took 10.10 s for all clients
to finish. The archive includes p99 alongside the pooled medians
and p95 values above.

## Resources for 16 clients making separate writes

| Engine | CPU scope | Median CPU | Peak RSS |
| --- | --- | ---: | ---: |
| EMDA | Whole embedded process | 215.8 ms | 8.58 MiB |
| SQLite | Whole embedded process | 535.2 ms | 9.08 MiB |
| LMDB | Whole Python process | 1135.6 ms | — |
| Redis | Timed Python client and server cgroup | 2107.0 ms client, 406.6 ms server | — |

The native drivers read Linux `VmHWM` inside each benchmark process.
Whole-process CPU includes setup and reopen verification. Redis
client and server CPU cover only the timed window. Redis reported
24.25 MiB server RSS before the timed work.

The [raw archive](raw-results.tar.gz) has the rotating matrix runner,
the source patch, exact core and binary hashes, timing samples,
resource counters, and four successful macOS smoke runs.

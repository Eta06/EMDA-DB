# Independent-witness durable KV at four and eight million keys

AtlasServer x86-64 ran on ext4 with virtio storage. Sixteen clients
each submitted 256 or 512 atomic requests of 1,000 keys. The
two EMDA executables used preallocated Store and synchronized
both the data file and independent commit boundary before
acknowledgement. The candidate uses the earlier
[inline short-key index](../2026-11-30-kv-inline-index-atlas/README.md).
Both tiers used three rotations across all five builds.

EMDA, SQLite 3.54.1 and LMDB 1.0.2 ran embedded on CPUs 0–1.
SQLite used WAL/FULL with a 15-second busy timeout. LMDB
synchronized data and metadata. Redis 8.12.0 used loopback TCP,
AOF, and appendfsync=always. Its server used CPUs 2–3. Client
process CPU and peak RSS include setup and reopen or restart
verification. Redis server CPU covers the timed window, and
server RSS is reported separately.

Each case checked every key and exact value after reopening or
restarting Redis. All 30 cases accounted for 184,320,000 exact
pairs. Process CPU covers the additional verification work, while
wall latency and keys/s describe the write window.

## 4,096,000 keys

| Engine | Write p50 / p95 / p99 (ms) | Wall (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| EMDA control | 28.762 / 38.491 / 43.924 | 7.662 | 534,601 | 14.456 | 590.75 | — |
| SQLite | 2.787 / 13.986 / 837.296 | 13.033 | 314,287 | 9.277 | 19.65 | — |
| LMDB | 57.685 / 136.944 / 232.880 | 15.106 | 271,150 | 11.044 | 650.35 | — |
| Redis TCP client | 52.641 / 92.931 / 118.904 | 14.798 | 276,793 | 27.644 | 54.62 | 13.909 / 543.40 |
| EMDA compact index | 27.088 / 37.922 / 43.656 | 6.936 | 590,538 | 14.919 | 362.80 | — |

| Compared with | Lower median write latency | Shorter completion | Lower client peak RSS |
| --- | ---: | ---: | ---: |
| EMDA control | 2/3 | 2/3 | 3/3 |
| SQLite | 0/3 | 3/3 | 0/3 |
| LMDB | 3/3 | 3/3 | 3/3 |
| Redis TCP client | 3/3 | 3/3 | 0/3 |

## 8,192,000 keys

| Engine | Write p50 / p95 / p99 (ms) | Wall (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| EMDA control | 26.830 / 38.182 / 43.755 | 13.843 | 591,772 | 28.968 | 1374.39 | — |
| SQLite | 3.112 / 40.475 / 1240.904 | 27.014 | 303,254 | 19.239 | 27.62 | — |
| LMDB | 53.059 / 112.511 / 144.725 | 27.971 | 292,876 | 21.091 | 1277.06 | — |
| Redis TCP client | 49.125 / 82.032 / 105.455 | 26.643 | 307,474 | 52.020 | 54.57 | 26.317 / 1059.97 |
| EMDA compact index | 27.154 / 36.567 / 42.222 | 14.323 | 571,965 | 28.820 | 663.04 | — |

| Compared with | Lower median write latency | Shorter completion | Lower client peak RSS |
| --- | ---: | ---: | ---: |
| EMDA control | 1/3 | 1/3 | 3/3 |
| SQLite | 0/3 | 3/3 | 0/3 |
| LMDB | 3/3 | 3/3 | 3/3 |
| Redis TCP client | 3/3 | 3/3 | 0/3 |

At 4,096,000 keys the candidate increased throughput by 10.5%
and reduced peak RSS by 38.6% against the EMDA control. At
8,192,000 keys, peak RSS fell by 51.8% against that control
and throughput fell by 3.3%. The 8,192,000-key candidate
completed every paired workload sooner than SQLite, LMDB
or Redis. Its 571,965 keys/s was 1.89× SQLite, 1.95× LMDB
and 1.86× Redis over local TCP. The EMDA control remained
slightly faster at that size.

SQLite led the candidate's write p50 in all six paired rounds
and used 27.62 MiB at the larger size. The candidate was faster
on p99 in the pooled samples at both sizes. At the larger
size, pooled write p99 was 42.22 ms for the candidate,
1,240.90 ms for SQLite, 144.73 ms for LMDB and 105.46 ms
for Redis. The batch results report atomic 1,000-key requests.
The single-key latency gaps are tracked in the separate
[short-load matrix](../2026-11-30-kv-inline-matched-atlas/README.md).

[Summary and paired results](summary.json) · [Raw fixtures and launcher](raw-results.tar.gz)

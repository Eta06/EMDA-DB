# EMDA-DB 0.3.1 document and key-value comparisons

The exact source tag `v0.3.1` (`e90e75dc`) ran on Raspberry Pi 5
with NVMe ext4. The embedded drivers and Python clients ran on CPUs
0–1. The disposable loopback servers ran on CPUs 2–3. Each workload ran
with 1, 3 and 16 clients, three rotated rounds, and fresh fixtures.
Every case verified its expected values after reopening the embedded
database or restarting the service.

## Documents

Each client replaced its own document in a 500-document fixture 150
times. The unique email lookup verified the new value after every
acknowledgement. The read-heavy variant added eight indexed lookups
of unchanged documents per replacement. The 90 cases verified 90,000
replacements, 450,000 indexed lookups and 45,000 reopened documents.

Both EMDA backends used synchronized witnessed commits. SQLite
3.49.1 used WAL with `synchronous=FULL`. MongoDB 9.0.8 used `w:1`
with journalled acknowledgement. PostgreSQL 19.0 used JSONB with
fsync, synchronous commit and full-page writes. The PostgreSQL and
MongoDB samples include Python driver, loopback and result decoding.

| Reads per replacement, 16 clients | Engine | Operations/s | Replace p50 / p95 (µs) | Lookup p50 / p95 (µs) |
| ---: | --- | ---: | ---: | ---: |
| 1 | EMDA ordinary | 13,215 | 2,437.29 / 2,817.29 | 12.65 / 24.54 |
| 1 | EMDA checkpoint | 1,767 | 11,190.46 / 46,300.51 | 23.78 / 34.24 |
| 1 | SQLite | 2,732 | 488.55 / 1,187.44 | 6.80 / 14.52 |
| 1 | MongoDB | 2,723 | 5,444.73 / 13,502.99 | 4,683.23 / 12,738.71 |
| 1 | PostgreSQL | 5,438 | 2,978.92 / 6,177.69 | 2,109.94 / 5,211.10 |
| 9 | EMDA ordinary | 49,594 | 2,643.16 / 4,925.95 | 8.50 / 16.30 |
| 9 | EMDA checkpoint | 8,449 | 11,273.10 / 46,821.98 | 10.43 / 22.70 |
| 9 | SQLite | 11,583 | 488.28 / 4,650.53 | 3.96 / 7.67 |
| 9 | MongoDB | 2,882 | 5,287.30 / 13,343.14 | 4,612.06 / 12,218.40 |
| 9 | PostgreSQL | 6,079 | 2,833.09 / 6,897.13 | 2,136.07 / 5,469.93 |

The SQLite indexed lookup had the lowest median in this fixture.
Ordinary EMDA led aggregate throughput at 16 clients. PostgreSQL
led throughput in the single-client one-read mix. Embedded CPU and
peak RSS include setup and reopen. The raw report records the timed
server and client CPU separately for the loopback cases.

## Key-value

Each client wrote 1,000 distinct 8-byte keys with 64-byte values and
checked the entire value immediately after each durable acknowledgement.
The 36 cases verified all 240,000 immediate reads and all 240,000 keys
after reopen. Redis 8.12.0 used AOF with `appendfsync=always`. LMDB
0.9.36 enabled data and metadata sync. LMDB and Redis used Python
bindings. The Redis measurements include loopback.

| Clients | Engine | Window (ms) | Write p50 / p95 (µs) | Read p50 / p95 (µs) |
| ---: | --- | ---: | ---: | ---: |
| 1 | EMDA ordinary | 1,064.74 | 1,022.77 / 1,130.59 | 1.28 / 3.22 |
| 1 | SQLite | 981.78 | 1,085.09 / 1,202.78 | 4.98 / 9.07 |
| 1 | LMDB | 1,026.98 | 1,008.74 / 1,069.98 | 2.85 / 6.98 |
| 1 | Redis | 1,297.27 | 1,181.09 / 1,251.26 | 99.74 / 120.48 |
| 16 | EMDA ordinary | 2,143.05 | 2,168.85 / 2,329.25 | 1.35 / 2.11 |
| 16 | SQLite | 10,001.67 | 462.67 / 1,120.55 | 4.52 / 7.59 |
| 16 | LMDB | 16,712.73 | 16,390.38 / 33,150.27 | 4.11 / 15.81 |
| 16 | Redis | 5,251.20 | 2,518.96 / 3,272.23 | 2,512.22 / 3,266.14 |

EMDA led the 16-client completion window and the median point-read
latency. SQLite led the single-client completion window and the
16-client individual write median.

Reported latency is the nearest-rank pooled p50 and p95. Throughput
and completion time are medians across the three trials. This fixture
covers small warm documents and short KV values. It compares end-to-end
costs for the listed adapters. Larger values, cold reads, and physical
power interruption need their own measurements.

## Reproduce

Build both examples with
`cargo build --locked --release --example document_contention_bench --example durable_kv_write_bench`.
The archived runner uses Python 3.11, psycopg 3.3.7, PyMongo 4.15.5,
redis-py 6.4.0, and LMDB binding 3.0.0. Run it in a disposable directory
with the tagged checkout in its `src` subdirectory and a Python virtual
environment at `venv`. The Docker images are pinned in the runner and
the tagged service adapter. See [the complete summary](summary.json) and
[raw results and runners](raw-results.tar.gz).

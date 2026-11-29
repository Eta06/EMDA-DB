# Durable document replacements and unique indexed lookups

The Raspberry Pi 5 fixture ran on NVMe with ext4. It preloaded 500
documents and used a unique email index. Each of one or three clients
updated its own document 1,000 times and looked up the new email after
each replacement. Each lookup checked the full returned document.
Three rotated rounds per case ended with a clean reopen or restart
and verification of every primary record and unique index mapping.

The embedded engines were EMDA ordinary and checkpoint storage at
`04dc82ae` and bundled SQLite 3.49.1. The local server controls were
MongoDB 9.0.8 and PostgreSQL 19.0, with binary and image identities in
the raw report. MongoDB used journaled acknowledgement with `w=1, j=true`
on one node. PostgreSQL reported synchronous commit, fsync and
full-page writes enabled. SQLite used WAL with `synchronous=FULL`.

EMDA and SQLite ran within the benchmark process on CPUs 0–1.
PyMongo and psycopg ran on those CPUs and reached disposable servers
on CPUs 2–3 over loopback. Their latencies include the client, local
transport and response decoding. Embedded CPU and peak RSS cover the
entire benchmark process including setup and reopen. The Pi did not
expose a cgroup memory counter for the servers.

## Raspberry Pi results

Latency values are pooled p50 and p95 in microseconds. Throughput is the
median run across the three rounds and counts both replacements and
lookups.

| Engine | Clients | Replace p50 / p95 | Lookup p50 / p95 | Operations/s |
| --- | ---: | ---: | ---: | ---: |
| EMDA ordinary | 1 | 1,091 / 1,293 | 13.54 / 50.04 | 1,798 |
| EMDA checkpoint | 1 | 1,091 / 1,254 | 16.51 / 54.96 | 1,785 |
| SQLite | 1 | 1,046 / 1,212 | 7.63 / 10.74 | 2,273 |
| MongoDB | 1 | 897 / 5,427 | 433.49 / 1,759.48 | 1,386 |
| PostgreSQL | 1 | 696 / 1,234 | 196.26 / 541.96 | 1,653 |
| EMDA ordinary | 3 | 2,162 / 2,475 | 15.44 / 38.15 | 2,761 |
| EMDA checkpoint | 3 | 3,285 / 3,888 | 19.41 / 50.89 | 1,737 |
| SQLite | 3 | 492 / 1,184 | 8.04 / 11.41 | 2,912 |
| MongoDB | 3 | 1,483 / 3,318 | 689.82 / 1,634.03 | 2,091 |
| PostgreSQL | 3 | 839 / 1,289 | 213.37 / 333.15 | 5,172 |

All 30 runs verified 60,000 indexed lookups and reopened 15,000 total
documents across the fixtures. Both EMDA modes used the V3 witness.
SQLite reported 151 explicit retries across the three-client runs.
The quiet-window samples and run order are recorded in the archive.

| Three-client workload | CPU scope | Median CPU | Median peak RSS |
| --- | --- | ---: | ---: |
| EMDA ordinary | Whole embedded process | 229.0 ms | 4.81 MiB |
| EMDA checkpoint | Whole embedded process | 341.0 ms | 6.86 MiB |
| SQLite | Whole embedded process | 160.0 ms | 4.94 MiB |
| MongoDB | Timed client / timed server cgroup | 2,068.8 / 1,625.6 ms | Unavailable |
| PostgreSQL | Timed client / timed server cgroup | 587.0 / 685.4 ms | Unavailable |

## Borrowed metadata experiment on the Mac

The candidate switches the document replacement path and planned reads
to the existing borrowed metadata reader. That reader still verifies the
stored bytes and charges the transaction's read budget and read set.
Three paired rounds on Apple M6 with APFS used 300 cycles per client
and measured both EMDA storage modes.

In an ordinary-store instrument using the same index and document
shape, 1,000 planned lookups used 21,000 allocation calls and 1,634,000
requested bytes, down from 24,000 and 1,794,000. One hundred replacements
used 6,500 calls and 544,580 bytes, down from 6,800 and 560,580. The
fixture checked each lookup and the last written value after reopening.
These are cumulative requested bytes for the measured calls.

| Storage | Clients | Median paired lookup p50 change | Replace p50 change | Whole-process CPU change |
| --- | ---: | ---: | ---: | ---: |
| Ordinary | 1 | +11.44% | +0.35% | +43.33% |
| Ordinary | 3 | −8.13% | −0.04% | −1.07% |
| Checkpoint | 1 | +4.19% | −0.47% | +12.60% |
| Checkpoint | 3 | −3.68% | −0.15% | −10.79% |

The borrowed metadata experiment reduced allocations. It was dropped
after ordinary-store CPU increased in all three one-client pairs.
The Pi comparison used the baseline engine.

## Document key reuse

The shipped change passes the key already encoded by each mutation to
the existing document read path. It leaves the underlying read, checks
and commit sequence in place. Compared with the same baseline, one
hundred replacements saved 200 allocation calls and 4,500 cumulative
requested bytes. The read-only control remained at 24,000 allocations
and 1,794,000 requested bytes for 1,000 planned lookups. This instrument
does not establish an elapsed speedup.

The [raw archive](raw-results.tar.gz) includes the complete Pi report,
Mac samples, hashes, both patches and both instruments.
Rerun the Pi workload with `--clients 1,3 --rounds 3 --cycles 1000
--documents 500 --servers mongo postgres --mongo-image mongo:9.0.8
--postgres-image postgres:19.0-bookworm` using the
[document contention runner](../../../scripts/document_contention_compare.py).

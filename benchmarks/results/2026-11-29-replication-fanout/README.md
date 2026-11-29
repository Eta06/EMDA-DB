# Authenticated replication fanout on three hosts

AtlasServer ran the leader at `81011ecc`. AydinServer and a Raspberry
Pi 5 ran independent followers. Each participating follower host ran
one worker for the data log and one for the SQL log. Both server
architectures were built in release mode from the same checked source.
Each fresh project started with a KV key, a document collection and
an SQL table.

Each run issued 120 sequences of three separately acknowledged writes
over hybrid TLS. Each sequence added a 16 KiB KV value, one document
and one SQL row. The client was on the same host as the leader. Three
rounds rotated the order of zero, one and two follower hosts. The
one-follower case always used AydinServer.

Followers began from independent authenticated seeds. They polled
the private source socket via SSH with pinned host keys. Reverse
loopback forwards and a controller-side forward relayed the SSH
connections between hosts. The fixture used a 128 KiB export page
cap and a 200 ms follower polling interval.

The source write rate divides acknowledged operations by the sum of
the timed three-write sequences. CPU counts time in the leader
worker over the write window, and peak RSS covers that worker since
launch. SSH and follower processes have separate resource usage.
Catch-up reports when the controller saw the last confirmed cursor
for either store on any follower, relative to when it received the
source workload report. It includes relay and controller observation
latency. It measures asynchronous archive catch-up.

| Follower hosts | Median source writes/s | Write sequence p95 (ms) | Median leader CPU (ms) | Median leader peak RSS (MiB) | Catch-up median / max (ms) | Data / SQL pages per follower |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 21 | 147.63 | 435.4 | 8.96 | — | — |
| 1 | 21 | 148.29 | 526.2 | 9.29 | 392.9 / 688.2 | 28–29 / 27–29 |
| 2 | 21 | 152.03 | 640.7 | 9.03 | 520.6 / 575.6 | 29–30 / 29–31 |

All nine runs completed 3,240 acknowledged writes. Each of the nine
follower project copies reached both authenticated checkpoint offsets,
fetched the checkpoint over the pinned channel, and restored with a
fresh encryption key. Reads over hybrid TLS then matched all 1,080 KV
values, 1,080 documents and 1,080 SQL rows across those copies. The
zero-follower controls checked all 1,080 values on their source workers.
A separate 12-sequence pilot also verified restoration on both follower
hosts.

Leader CPU rose 47% from zero to two follower hosts. The source write
rate stayed near 21 operations/s at the serial request rate of this
fixture. The result covers source overhead and follower catch-up at
that load. Partitioned request throughput and saturated replication
capacity require separate measurements.

The [raw archive](raw-results.tar.gz) includes timing samples, confirmed
cursor values, build hashes, platform details and the exact fixture
drivers. The controller needs Python 3.15 with the hybrid TLS group,
SSH access to the three test hosts, and matching release binaries
for both architectures. The fixture creates separate private project
directories, an isolated localhost SSH listener and temporary
loopback tunnels. The leader rejects general commands from both test
identities. The controllers on Atlas and macOS use the checked Python SDK.

## Faster Python client

The same release workers and fixture repeated all nine cases with
the [Python TCP change](../2026-11-29-python-tcp-nodelay/README.md).
Both the leader driver and the restored-project verification used the
updated client. The 128 KiB page cap, polling interval, fixture values
and relay path were held fixed.

| Follower hosts | Median source writes/s | Write sequence p95 (ms) | Median leader CPU (ms) | Median leader peak RSS (MiB) | Catch-up median / max (ms) | Data / SQL pages per follower |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 336 | 11.23 | 291.6 | 8.87 | — | — |
| 1 | 320 | 11.37 | 305.7 | 8.84 | 9548.5 / 10152.1 | 18–18 / 3–3 |
| 2 | 306 | 13.87 | 317.9 | 8.83 | 9952.3 / 9964.0 | 18–18 / 2–4 |

The burst reached 306 acknowledged writes/s with two follower hosts.
Every follower restored all expected values in the same nine-copy
verification. At this rate the 16 KiB KV items drove a backlog in the
data log. Each data follower applied 18 pages, and the final confirmed
cursor arrived at the controller about ten seconds after the source
workload report. The short SQL stream applied two to four pages per
follower. Leader CPU measures the write window. Catch-up completed
in a separate, later window.

The [follow-up archive](fast-client-results.tar.gz) contains the exact
timings, cursor observations, SDK hash and runner variants. A Mac
disk-full error interrupted the first attempt at the third case.
The controller retained the two verified cases, reclaimed build-cache
space and repeated the interrupted case on fresh fixture directories.

# Equal total resource budget, mixed KV

AtlasServer Linux x86-64, engine and harness `5bde56bc506df37eb686fe27ea7f225b1ec996db`,
release build with `server,packed-sql`. Server SHA-256
`323a69eee5e6e37a63997d486d7086bcfac4bbc0c6667e7720350cbae7fb1708`.

[One client](c1/table.md) and [four clients](c4/table.md) used 256 preloads
and 1,000 timed operations per client per round, 64-byte values and three
rounds. All six profiles passed plan matching, read and final-state checks,
and the OOM checks at each concurrency. The twelve JSON files include
individual rounds. The 90,000 timed operations exclude preload and verification.

| Median of round p50 values, µs | GET | Insert | Overwrite | Delete |
| --- | ---: | ---: | ---: | ---: |
| Ordinary, one client | 122 | 979 | 971 | 977 |
| Economy, one client | 119 | 983 | 982 | 988 |
| PostgreSQL, one client | 194 | 595 | 605 | 591 |
| Ordinary, four clients | 170 | 1756 | 1765 | 1768 |
| Economy, four clients | 200 | 1841 | 1831 | 1846 |
| PostgreSQL, four clients | 280 | 843 | 846 | 824 |

At four clients ordinary and economy reached 3,424 and 3,206 ops/s.
PostgreSQL reached 5,929. The median gap in these runs is on mutations.
Investigate commit wait separately from CPU and transport before changing
the write path. SQLite had a 0.506 ms median round p99 yet an 831 ms
median round maximum. The percentile alone hides stalls.

## Interpretation

Each deployment has four CPUs and 1,024 MiB including the Python driver,
with swap disabled. Servers and drivers each get half. SQLite runs in
the driver process and can use the whole allocation. EMDA uses persistent
hybrid TLS sessions, the other servers use plaintext loopback, and SQLite
uses an embedded WAL with FULL synchronization. Redis uses AOF always,
MongoDB journaled writes and PostgreSQL synchronous durable commits.
These modes have distinct recovery contracts. The comparison describes
these deployments on a shared host with a small working set.

The tables include driver CPU and device counters over preload, timed work
and verification. Peak bounds use the maximum and sum of independent
container peaks, including file cache. Device rows can overlap on layered
storage. No energy, monetary cost, cold-start or idle conclusion follows.
One run order per concurrency and three rounds limit tail comparisons.

## Reproduction

Use a disposable Linux x86-64 export of the named revision with Docker,
Python and the pinned lab images. Copy [run.sh](run.sh) into the export
root and run `bash run.sh`. It builds the server and installs drivers in
that export. The replay script pins the observed Rust image digest and
transitive dnspython version. Use a fresh directory for every run.
Regenerate either table from the repository root with
`python3 -m scripts.benchmarks.kv_competitors.report DIRECTORY --include-driver`
using the corresponding c1 or c4 directory.

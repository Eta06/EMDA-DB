# Durable KV mixed scaling with 4,096 requests per client

The rotated matrix ran on Pi 5 NVMe ext4. EMDA used the
preallocated Store and streamed fixture generation. SQLite
3.54.1 used WAL/FULL, and LMDB 1.0.2 synchronized data and
metadata. Those three engines used embedded APIs on CPUs 0–1.
Redis 8.12.0 used loopback TCP and AOF `appendfsync=always`,
with the server on CPUs 2–3. Process CPU and peak RSS include
setup and reopen. Redis server CPU covers the timed window,
and the client and server memory readings are shown separately.

The first attempt ended at SQLite's 15-second busy limit with
`SQLITE_BUSY` in a 16-client case. Its ten completed cases
verified 122,880 exact pairs. They are retained as a partial
attempt, outside the results below. The retry preserved the
two frozen EMDA binaries and used a separate pinned SQLite
binary that reported a 900-second busy timeout. The lock waits
are in the timed requests. Both versions use identical
durability settings.

## Mixed with 4,096 requests per client

20 cases verified 778,240 exact key/value pairs after reopening.

| Clients | Keys per case | Engine | Write p50 / p95 / p99 (ms) | Window (s) | Keys/s | CPU (s) | Peak RSS (MiB) | Redis server CPU (s) / RSS (MiB) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 12,288 | EMDA control | 0.493 / 0.622 / 0.722 | 2.120 | 5,797 | 0.299 | 5.47 | — |
| 3 | 12,288 | EMDA candidate | 0.489 / 0.592 / 0.826 | 2.120 | 5,796 | 0.306 | 5.93 | — |
| 3 | 12,288 | SQLite | 0.461 / 1.127 / 1.340 | 7.653 | 1,606 | 0.448 | 5.89 | — |
| 3 | 12,288 | LMDB | 3.086 / 5.727 / 8.573 | 13.168 | 933 | 1.245 | 20.05 | — |
| 3 | 12,288 | Redis TCP client | 2.098 / 2.927 / 6.496 | 13.409 | 916 | 3.261 | 35.05 | 0.895 / 26.62 |
| 16 | 65,536 | EMDA control | 0.606 / 2.002 / 3.532 | 3.630 | 18,054 | 1.067 | 21.88 | — |
| 16 | 65,536 | EMDA candidate | 0.569 / 1.915 / 2.398 | 3.408 | 19,232 | 0.925 | 21.98 | — |
| 16 | 65,536 | SQLite | 1.001 / 3.751 / 6.488 | 100.326 | 653 | 3.013 | 11.41 | — |
| 16 | 65,536 | LMDB | 16.673 / 64.805 / 195.790 | 103.794 | 631 | 6.758 | 35.07 | — |
| 16 | 65,536 | Redis TCP client | 2.983 / 6.878 / 12.186 | 31.201 | 2,100 | 19.238 | 40.22 | 3.071 / 33.04 |

At 16 clients the candidate finished in 3.408 seconds versus
3.630 for the previous EMDA. Candidate CPU fell 13.3% and
p99 fell from 3.532 to 2.398 ms. The fastest competing
completion window was Redis at 31.201 seconds. The candidate
used 21.98 MiB peak RSS, compared with SQLite's 11.41 MiB.
The candidate's three-client p99 rose from 0.722 to 0.826 ms.

The 16-client median ordering varied by round. The SQLite
and candidate write medians were 0.463 and 0.557 ms in the
first round, then 2.256 and 0.601 ms in the second. SQLite's
whole-window time rose from 39.215 to 161.438 seconds, and all
other engines also took longer in round two. The source of the
variation was not captured. These data do not close either
remaining median gap in the original 1,000-request workload.

The [summary](summary.json) includes read percentiles,
throughput, per-process resources and fingerprints. The
[raw archive](raw-results.tar.gz) retains the failed
attempt, the complete retry, the commands and the two reports.
The next 262,144-key mixed tier is running independently of
the completed [four-million-key batch scale](../2026-11-29-kv-batch-scale/README.md).

# Snapshot-free point KV over authenticated TLS

The [initial service comparison](../2026-11-30-kv-tls-service-baseline/README.md)
stopped on the first sixteen-client EMDA case when point
requests exhausted Store's aggregate snapshot budget. The
fix routes point reads through the published KV index and
blind writes through the existing DB02 atomic batch coordinator
without taking document transaction snapshots. Blind batches
check the server deadline before queue submission and await
the existing durable outcome after admission. Authorization,
project admission, and byte and key quotas precede or apply
inside the operation as before.

The same TLS harness as the initial comparison reran the
failing case with the fixed release binary on AtlasServer,
clients on CPUs 0–1 and server on CPUs 2–3. Sixteen clients
wrote and immediately read 1,000 distinct values each. After
a controlled server restart, the runner read **16,000 exact
pairs** from the reopened store.

| Clients | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (ms) | Window (s) | Keys/s | Client / server CPU (s) | Client / server peak RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | 16.044 / 27.561 / 33.752 | 11.057 / 20.358 / 25.272 | 28.669 | 558 | 39.078 / 49.580 | 42.84 / 10.45 |

This is one release validation run of the formerly failing
service case. The embedded SQLite targets and the Redis
transport measurements retain their corresponding fixtures.
It does not supply a fresh rotated comparison with Redis.

Warnings-denied server Clippy and 34 Rust tests passed.
The regression test disables snapshot admission, exercises
point writes, reads, deletion and an expired request, and
checks persistent results after reopening. All three Python
SDK integration tests passed against the fixed release server,
including peer checks and shard routing.

[Verified summary](summary.json) · [Raw samples, source
patch, tests and replay](raw-results.tar.gz)

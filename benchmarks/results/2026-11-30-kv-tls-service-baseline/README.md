# Durable single-key KV over authenticated TLS

AtlasServer ran all services over loopback TCP with server CPUs
2–3 and client CPUs 0–1. The fixture was on ext4 virtio storage.
The release build used the production EMDA server at `da92f1ea`
and its default witnessed Store. The Python SDK requires hybrid
`X25519MLKEM768` and `TLS_AES_256_GCM_SHA384`. Each EMDA
operation opens a connection and sends one authenticated
request.

Redis 8.12.0 used TLS 1.3, password authentication, AOF
and `appendfsync always`. One mode opened a persistent Redis
connection per client and established it before the timed
window. The other opened a new authenticated Redis connection
for every individual SET or GET. These services have different
protocols, credential scopes and TLS key exchange requirements.

Each client wrote 1,000 distinct 64-byte values and immediately
read each one back. All one- and three-client rounds completed.
The first sixteen-client Redis reconnect case also completed.
Those **19 cases verified 52,000 exact pairs** after restarting
the respective servers. The matrix then stopped during the
first sixteen-client EMDA case when a KV read returned `internal`.
No timing for that failed case is reported.

This service benchmark is separate from the
[native embedded comparison](../2026-11-30-kv-packed-current/README.md#pinned-single-key-comparison-on-pi-5)
with SQLite, LMDB and non-TLS Redis TCP.

Request percentiles pool samples across rounds. Window and
resources are round medians. Keys/s counts write-and-read
pairs in the same timed window. Client CPU starts after
connections warm in persistent mode. Server CPU brackets the
client run, including setup of any persistent connections.
Peak RSS covers startup through the timed window. Restart
verification is outside those sampled intervals.

| Clients | Rounds | Service | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (ms) | Window (s) | Keys/s | Client / server CPU (s) | Client / server peak RSS (MiB) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 3 | EMDA hybrid TLS per request | 3.744 / 5.347 / 6.706 | 2.538 / 3.549 / 4.051 | 6.844 | 146 | 2.615 / 3.320 | 38.38 / 8.20 |
| 1 | 3 | Redis persistent TLS | 1.193 / 1.819 / 3.010 | 0.223 / 0.361 / 0.459 | 1.517 | 659 | 0.346 / 0.230 | 40.11 / 20.29 |
| 1 | 3 | Redis TLS per request | 6.709 / 9.325 / 10.748 | 5.310 / 7.185 / 8.405 | 12.520 | 80 | 7.056 / 5.640 | 40.79 / 20.20 |
| 3 | 3 | EMDA hybrid TLS per request | 4.806 / 7.433 / 9.005 | 3.126 / 4.896 / 5.989 | 8.255 | 363 | 6.819 / 8.960 | 38.92 / 9.66 |
| 3 | 3 | Redis persistent TLS | 1.751 / 3.120 / 3.931 | 1.086 / 2.591 / 3.433 | 2.784 | 1,078 | 1.151 / 0.470 | 40.45 / 20.69 |
| 3 | 3 | Redis TLS per request | 10.641 / 16.749 / 20.432 | 9.458 / 15.257 / 18.560 | 21.821 | 137 | 17.591 / 14.720 | 42.01 / 20.51 |
| 16 | 1 | Redis TLS per request | 39.545 / 50.872 / 57.232 | 38.936 / 50.023 / 57.176 | 79.839 | 200 | 82.237 / 64.680 | 49.49 / 22.54 |

EMDA led Redis's reconnect configuration on both completed
client counts. Persistent TLS Redis led both EMDA and Redis
reconnect on median write latency, median read latency and
throughput. These are protocol and connection-policy comparisons
as configured, including the application SDKs.

A separate sixteen-client diagnostic run used the same source
with temporary transaction-failure logging. It reproduced
the failure and identified an aggregate snapshot rejection.
The service submitted point KV requests through a document
transaction. Each admitted view charged its full index key
count against Store's combined 65,536-key snapshot limit.
Concurrent point operations exhausted that budget even though
they had room under the project's live-key and log limits.
The diagnostic is excluded from all performance values.

[Verified prefix and failure classification](summary.json) ·
[Raw samples, build and diagnostic output](raw-results.tar.gz)

# Durable single-key KV over authenticated TLS

AtlasServer ran all services over loopback TCP with server CPUs
2–3 and client CPUs 0–1. The fixture was on ext4 virtio storage.
The release build used the production EMDA server at `2bc4e84e`
and its default witnessed Store with the snapshot-free point KV path. The Python SDK requires hybrid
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
read each value back. Three rotated rounds at one, three and
sixteen clients verified **180,000 exact key/value pairs across
27 cases**, reading the results again after restarting each server
on the same files. Results belong to this TLS service fixture.
The separate [native embedded comparison](../2026-11-30-kv-packed-current/README.md#pinned-single-key-comparison-on-pi-5)
reports the SQLite and LMDB results and the original Redis
TCP condition without TLS.

Request percentiles pool samples across rounds. Window and
resources are round medians. Keys/s counts write-and-read
pairs in the same timed window. Client CPU starts after
connections warm in persistent mode. Server CPU brackets the
client run, including setup of any persistent connections.
Peak RSS covers startup through the timed window. Restart
verification is outside those sampled intervals.

| Clients | Service | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (ms) | Window (s) | Keys/s | Client / server CPU (s) | Client / server peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA hybrid TLS per request | 3.650 / 4.976 / 6.524 | 2.437 / 3.289 / 3.767 | 6.487 | 154 | 2.434 / 3.130 | 38.48 / 7.66 |
| 1 | Redis persistent TLS | 1.112 / 1.916 / 3.364 | 0.200 / 0.306 / 0.383 | 1.483 | 674 | 0.313 / 0.210 | 40.19 / 20.23 |
| 1 | Redis TLS per request | 5.879 / 7.873 / 9.281 | 4.695 / 6.293 / 7.178 | 10.745 | 93 | 5.949 / 4.900 | 40.86 / 20.15 |
| 3 | EMDA hybrid TLS per request | 4.852 / 7.366 / 8.951 | 3.103 / 4.846 / 5.820 | 8.239 | 364 | 6.918 / 8.880 | 39.02 / 8.27 |
| 3 | Redis persistent TLS | 1.813 / 2.954 / 3.984 | 1.101 / 2.565 / 3.361 | 3.139 | 956 | 1.117 / 0.470 | 40.63 / 20.56 |
| 3 | Redis TLS per request | 9.664 / 14.852 / 17.623 | 8.669 / 13.416 / 16.041 | 18.678 | 161 | 14.786 / 12.910 | 42.26 / 20.39 |
| 16 | EMDA hybrid TLS per request | 15.321 / 26.599 / 32.614 | 10.539 / 19.632 / 24.656 | 28.323 | 565 | 38.703 / 48.580 | 42.77 / 10.65 |
| 16 | Redis persistent TLS | 2.898 / 5.045 / 6.636 | 2.890 / 5.014 / 6.539 | 6.076 | 2,633 | 7.204 / 1.490 | 43.99 / 22.13 |
| 16 | Redis TLS per request | 43.602 / 56.638 / 66.136 | 42.843 / 55.826 / 64.838 | 88.101 | 182 | 92.121 / 70.930 | 49.63 / 22.52 |

Redis with persistent TLS led every paired write median, write
p99 and completion window. EMDA led those three measures in
every paired case against Redis with one connection per request.
At sixteen clients the three modes reached 2,633, 565 and 182
keys/s, respectively. EMDA's server peak RSS was 10.65 MiB,
versus 22.13 MiB for persistent Redis and 22.52 MiB for Redis
reconnect. Client and server CPU are measured separately under
each service's TLS policy.

All three sixteen-client EMDA rounds completed. The earlier
[service baseline](../2026-11-30-kv-tls-service-baseline/README.md)
failed on the first such run. The
[snapshot fix report](../2026-11-30-kv-tls-snapshot-fix/README.md)
documents the code change, release tests and first repeat.

The November 30 release check used the [current SQLite release](https://sqlite.org/releaselog/current.html),
the [Redis latest GA release](https://github.com/redis/redis/releases/tag/8.12.0),
and the [LMDB change log](https://github.com/openldap/openldap/blob/master/libraries/liblmdb/CHANGES).
The pinned versions remain SQLite 3.54.1, Redis 8.12.0, and LMDB 1.0.2.

[Timing and resource summary](summary.json) ·
[Raw samples, binary fingerprints and replay](raw-results.tar.gz)

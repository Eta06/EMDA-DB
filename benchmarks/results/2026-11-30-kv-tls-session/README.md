# Persistent authenticated hybrid TLS for point KV on Atlas

The standalone service now supports explicit sequential sessions
negotiated with ALPN `emda-session-v1`. Each frame runs the normal
credentials, dataset authorization, admission, and durable write
path. Connections retain the same server authentication and hybrid
TLS 1.3. A session is bounded by an idle timeout and 8,192 exchanges.
The server protocol and Rust SDK API are documented in the
[self-hosted server guide](../../../docs/SELF_HOSTED_SERVER.md).

Atlas ran the same candidate release binary in both EMDA modes.
The single-request mode opens a fresh connection per write and read.
The session mode uses one warmed hybrid TLS connection per client
and sends a full authenticated frame for each operation. The
benchmark uses the Python client for single requests and a small
Python wire adapter for sessions. Rust integration tests exercise
the public SDK separately. Redis 8.12.0 used warmed authenticated
TLS 1.3 connections and AOF `appendfsync always`. Its standard TLS
configuration held the previous benchmark's transport conditions.
The embedded KV comparison runs on a separate fixture.

Clients used CPUs 0–1 and servers used CPUs 2–3 on x86-64 ext4.
Three rotated rounds at each of one, three, and sixteen clients
wrote and immediately read 1,000 distinct 64-byte values per client.
All 27 cases verified all **180,000 exact pairs after server restart**.
EMDA's restart verification uses explicit sessions in chunks of at
most 4,096 keys for both write modes. Redis also checks the total key
count. Grouped results pool write/read samples per cell. The total
window and resource metrics use medians across rounds. Client CPU
covers the timed window. Server CPU brackets the workload, including
connection setup. Peak RSS covers the client or server process.

Warnings-denied Clippy, 15 Rust server/session tests, and three
Python integration tests passed. The release was built from the
recorded source base and patch. The benchmark and build logs agree
on the binary digest.

## Latency, throughput, and resources

| Clients | Service | Write p50 / p95 / p99 (ms) | Read p50 / p95 / p99 (ms) | Window (s) | Keys/s | Client / server CPU (s) | Client / server peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | EMDA hybrid TLS per request | 3.961 / 5.410 / 6.584 | 2.729 / 3.629 / 4.191 | 6.792 | 147 | 2.603 / 3.320 | 38.51 / 7.65 |
| 1 | EMDA persistent hybrid TLS | 1.143 / 1.675 / 2.424 | 0.182 / 0.289 / 0.379 | 1.335 | 749 | 0.248 / 0.280 | 38.52 / 7.66 |
| 1 | Redis persistent TLS | 1.324 / 2.087 / 3.288 | 0.256 / 0.401 / 0.642 | 1.603 | 624 | 0.390 / 0.250 | 40.16 / 20.33 |
| 3 | EMDA hybrid TLS per request | 5.354 / 8.323 / 10.277 | 3.394 / 5.415 / 6.759 | 8.918 | 336 | 7.312 / 9.410 | 39.02 / 8.22 |
| 3 | EMDA persistent hybrid TLS | 1.990 / 3.329 / 4.570 | 0.222 / 0.492 / 0.959 | 2.265 | 1,324 | 0.817 / 0.720 | 38.87 / 7.96 |
| 3 | Redis persistent TLS | 1.855 / 3.182 / 4.098 | 1.147 / 2.666 / 3.490 | 2.955 | 1,015 | 1.188 / 0.490 | 40.66 / 20.67 |
| 16 | EMDA hybrid TLS per request | 16.938 / 29.521 / 36.233 | 11.739 / 21.883 / 27.794 | 30.954 | 517 | 42.480 / 52.460 | 42.95 / 10.59 |
| 16 | EMDA persistent hybrid TLS | 2.632 / 4.471 / 6.010 | 0.757 / 2.341 / 3.435 | 3.683 | 4,344 | 5.646 / 2.400 | 42.51 / 9.90 |
| 16 | Redis persistent TLS | 3.095 / 5.403 / 7.102 | 3.089 / 5.366 / 7.059 | 6.283 | 2,546 | 7.805 / 1.550 | 44.13 / 22.00 |

The session finished before single-request EMDA and persistent Redis
in all nine paired runs. At sixteen clients it reached 4,344 keys/s
versus 517 for single-request EMDA and 2,546 for Redis. Compared with
single-request EMDA, the sixteen-client session cut client CPU from
42.480 to 5.646 seconds and server CPU from 52.460 to 2.400 seconds.
Redis used 1.550 server CPU seconds and 22.00 MiB peak server RSS,
against EMDA's 2.400 seconds and 9.90 MiB.

Redis retained the three-client write p50 and p99 in all three
matched rounds. At one and sixteen clients, EMDA led write p50
in all three and write p99 in two of three rounds each. The
full per-round pairing is in the verified summary. These are
loopback TLS service results. The SQLite write-median targets
remain open in the [separate embedded matrix](../2026-11-30-kv-current-refresh-mixed/README.md).

[Verified summary](summary.json) · [Raw samples and replay](raw-results.tar.gz)

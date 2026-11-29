# Python client TCP latency

The Python SDK now enables `TCP_NODELAY` before connecting. The
change applies to each TCP socket used for hybrid TLS requests. The
same AtlasServer release worker served both SDK variants. Their only
difference was the socket option.

Four alternating pairs each timed 40 authenticated status requests and
30 separate durable one-row SQL commits per variant. Each request used
a fresh loopback TCP connection with hybrid TLS and a P-256 certificate.
All 240 inserted rows matched the expected IDs after restarting the
worker. The first reopen verification hit the service result-row limit.
The rerun verified the same stored rows using four bounded reads.

| Request | Baseline p50 / p95 (ms) | With TCP_NODELAY p50 / p95 (ms) |
| --- | ---: | ---: |
| Project status | 44.001 / 46.500 | 1.545 / 2.183 |
| Durable SQL insert | 47.677 / 48.607 | 3.137 / 3.828 |

The Atlas status and insert medians fell by 96% and 93%, respectively.
On macOS, three alternating pairs of 80 durable one-row commits
showed similar total medians, 356.3 ms before and 353.1 ms after.
All 480 rows across the macOS runs verified after reopen. The measured
gain depends on the TCP stack and workload. The Python SDK integration
suite passed on both macOS and AtlasServer.

The [raw archive](raw-results.tar.gz) includes the SDK patch, paired
timing samples, fixture drivers, build identity and test logs.

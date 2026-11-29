# Vectored TLS socket writes

Rustls can offer several queued ciphertext buffers in one call. The
deadline-aware socket now forwards those buffers to the underlying transport
as a vectored write. It sets the remaining send timeout before the call and
uses the scalar socket write for a single buffer.

The macOS comparison used separate release binaries on Apple M6, macOS
27.0 and APFS. It compared `ba6cbb5b` with the source patch in the archive.
Clients opened a fresh hybrid TLS connection for each request. Both binaries
used P-256 certificates and the same configured limits. The status workload
sent 1,000 requests per client. The SQL workload sent 150 separate durable
one-row commits per client and checked all values after restart.

Wall, CPU and peak RSS are paired-run medians. Request p95 pools the samples.
The 16-client SQL case ran eight pairs. Other cases ran three pairs.
Arrows read baseline → candidate.

| Workload | Clients | Wall ms | Server CPU ms | Request p95 ms | Peak worker RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Authenticated status | 1 | 298.6 → 293.1 | 82.2 → 79.2 | 0.355 → 0.353 | 5.97 → 5.98 |
| Authenticated status | 16 | 2,219.0 → 2,165.3 | 2,114.0 → 2,027.0 | 3.439 → 3.364 | 6.92 → 6.92 |
| Durable one-row SQL commits | 1 | 655.5 → 644.4 | 61.5 → 57.4 | 5.987 → 5.919 | 7.39 → 7.47 |
| Durable one-row SQL commits | 16 | 1,086.4 → 1,092.4 | 606.0 → 591.5 | 8.694 → 8.772 | 9.12 → 8.98 |

The 16-client status workload used about 4% less server CPU. Across eight
pairs of 16-client SQL writes, server CPU fell about 2.4% and median wall
time was roughly flat. The p95 moved from 8.694 to 8.772 ms. The matrix
verified 102,000 status responses and 39,300 rows after restart.

## Raspberry Pi 5 syscall trace

The independent trace used debug binaries and the server's TLS 1.3 classical
compatibility mode. It verified 1,000 authenticated status calls per version
and repeated the comparison with 200 reads of a 48 KiB KV value. The latter
responses contain 96 KiB of hexadecimal value text. The large run also
includes the single seed write.

| Workload | Socket sends and vectored writes | `setsockopt` calls |
| --- | ---: | ---: |
| 1,000 status calls | 5,004 → 3,004 | 9,001 → 7,001 |
| 200 large KV reads plus setup | 2,209 → 607 | 3,023 → 1,421 |

The send count sums `sendto`, `sendmsg` and `writev`. CPU and latency come
from the untraced macOS hybrid TLS tests. Server and service tests passed
on both platforms, including a deadline test that checks an expired
vectored write sends zero bytes.

The [raw archive](raw-results.tar.gz) includes the source patch, executable
hashes, every individual request sample and the Linux syscall traces.

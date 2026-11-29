# TLS connection handler reuse

The service keeps up to four idle connection handlers. A completed handler
releases its connection slot and can take a new admitted socket. It exits
after 250 ms without an assignment or when shutdown begins. Each socket has
its own TLS state and deadline. Shutdown wakes idle handlers and drains
admitted requests.

Three paired macOS rounds compared release binaries on Apple M6, macOS 27.0
and APFS. The baseline server was `e4b48aa8`. Both sides used P-256
certificates, fresh hybrid TLS connections per request and identical server
caps. Each workload ran in a new dedicated worker. A client issued either
1,000 authenticated status calls or 150 durable single-row SQL commits.

Arrows read one thread per connection → handler reuse. Wall, server CPU and
peak RSS are medians across the three pairs. The request p95 pools each
workload's calls.

| Workload | Clients | Wall ms | Server CPU ms | p95 request ms | Peak worker RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Authenticated status | 1 | 298.9 → 305.6 | 92.8 → 83.8 | 0.359 → 0.433 | 6.08 → 5.95 |
| Authenticated status | 16 | 2,212.2 → 2,190.5 | 2,371.3 → 2,087.1 | 3.384 → 3.361 | 6.80 → 6.88 |
| Durable one-row writes | 1 | 644.4 → 645.2 | 66.1 → 58.0 | 5.972 → 5.173 | 7.52 → 7.38 |
| Durable one-row writes | 16 | 1,130.6 → 1,101.4 | 672.4 → 623.9 | 8.704 → 8.687 | 8.83 → 9.17 |

The 16-client status runs used 12% less server CPU. The 16-client durable
write runs used 7% less server CPU and showed a small rise in peak RSS.
Single-client status p95 rose from 0.359 to 0.433 ms in these samples.
The matrix checked 102,000 status responses and 15,300 rows after restart.

A separate Raspberry Pi 5 trace used debug binaries and the TLS 1.3
classical compatibility path to count successful thread creations. It
verified 1,000 sequential authenticated status responses per binary.
Linux reported 1,000 `clone` calls before the change and two after it.
The macOS measurements above used hybrid TLS and ran without tracing.
The server and service tests passed on both platforms.

The [raw archive](raw-results.tar.gz) contains the source patch, binary hashes,
benchmark commands, request samples and independent thread-creation traces.

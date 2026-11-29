# Deadline-aware TLS I/O with readiness waits

The server uses nonblocking sockets for inbound TCP and Harbor's Unix
worker connections. Each transfer checks its absolute deadline before
trying I/O. A full send buffer or an empty receive buffer makes the handler
wait for readiness with the remaining time. A retry checks the deadline
again. This applies to scalar and vectored writes.

Paired release runs on Apple M6, macOS 27.0 and APFS compared `7050c9cf`
with the exact patch in the archive. Every request opened a fresh hybrid
TLS connection with a P-256 certificate. Status clients made 1,000 calls.
Write clients made 150 separate durable one-row commits and checked each
value after restart. The 16-client write workload ran eight alternating
pairs. The other cases ran three pairs.

Arrows read baseline → candidate. Wall, CPU and peak RSS are medians.
Request p95 pools samples from each workload.

| Workload | Clients | Wall ms | Server CPU ms | Request p95 ms | Peak worker RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Authenticated status | 1 | 297.7 → 298.1 | 79.5 → 79.7 | 0.356 → 0.357 | 6.02 → 5.98 |
| Authenticated status | 16 | 2,211.3 → 2,167.9 | 2,044.0 → 2,066.0 | 3.447 → 3.366 | 6.94 → 6.86 |
| Durable one-row SQL commits | 1 | 725.2 → 669.3 | 60.6 → 62.7 | 6.035 → 6.031 | 7.47 → 7.36 |
| Durable one-row SQL commits | 16 | 1,099.8 → 1,077.0 | 615.5 → 601.0 | 8.766 → 8.641 | 9.14 → 8.90 |

The 16-client writes measured about 2% lower elapsed time, 2.4% lower
server CPU and a small decrease in peak RSS. Server CPU rose about 1% in
the 16-client status case. The matrix verified 102,000 status responses
and 39,300 rows after restart.

## Raspberry Pi 5 syscall trace

A separate diagnostic used debug binaries and the TLS 1.3 classical
compatibility path. It verified 300 authenticated status calls and 200
reads of a 48 KiB value per binary. The read trace includes one seed write.
The filtered trace includes read attempts that returned `WouldBlock` and
the resulting readiness waits.

| Workload | Filtered calls | `setsockopt` | `ppoll` |
| --- | ---: | ---: | ---: |
| Authenticated status | 4,509 → 4,147 | 2,101 → 301 | 303 → 1,022 |
| Large KV reads plus setup | 3,050 → 2,893 | 1,421 → 202 | 204 → 735 |

The server and service suites passed on macOS and Linux. Tests exercised
a stalled read, peer EOF, an expired vectored write and a write blocked
by a full send buffer. The integration suites exercised Harbor's Unix
transport and the remote key API.

The [raw archive](raw-results.tar.gz) includes the source patch, binary hashes,
timing samples, paired-run commands and separate Linux syscall traces.

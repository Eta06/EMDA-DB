# Sending the TLS reply and close alert together

The server now queues the final response and TLS `close_notify` before
flushing. It still flushes and retries if rustls reaches its configured
output limit partway through a reply. The same deadline-aware socket
handles the write. Worker replies, Harbor ingress replies and remote key
management replies retain the same length-prefixed format and orderly
TLS shutdown.

## macOS release comparison

Apple M6, macOS 27.0 and APFS. The baseline was `0e0bab97`. The archive
contains the exact candidate patch. Every request opened a fresh hybrid
TLS connection using a P-256 certificate. Status clients made 1,000
calls each. Write clients made 150 separate durable one-row commits each.
The 16-client write case ran eight alternating pairs. Each other case
ran three pairs. The harness verified 102,000 status replies and checked
39,300 committed rows after reopening.

Arrows read baseline → candidate. Wall time, server CPU and peak RSS are
medians across runs. Request p95 pools samples within each case.

| Workload | Clients | Wall ms | Server CPU ms | Request p95 ms | Peak worker RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Authenticated status | 1 | 304.8 → 293.3 | 81.7 → 79.5 | 0.374 → 0.361 | 5.92 → 5.97 |
| Authenticated status | 16 | 2,333.5 → 2,210.5 | 2,186.3 → 2,034.9 | 3.564 → 3.643 | 6.91 → 6.91 |
| Durable one-row SQL commits | 1 | 664.7 → 586.6 | 62.2 → 42.2 | 5.972 → 5.091 | 7.38 → 7.42 |
| Durable one-row SQL commits | 16 | 1,099.3 → 1,102.9 | 607.0 → 564.4 | 8.727 → 8.671 | 8.84 → 9.00 |

Server CPU fell in six of the eight 16-client write pairs. The median
server CPU was 7.0% lower with similar elapsed time and 0.16 MiB more peak
RSS. At 16 clients, status request p95 rose 2.2% despite lower median
elapsed time. The three one-client write pairs varied from 5% more CPU
to 51% less CPU, so the median there is sensitive to run variation.

## Raspberry Pi 5 socket trace

A Linux 6.12 diagnostic used debug binaries and TLS 1.3 classical
compatibility. Each binary served 300 authenticated status calls and
200 reads returning the same 48 KiB value. The large trace includes one
seed write. Socket write counts sum `sendto`, `sendmsg` and `writev`.
The filtered totals also count socket configuration, reads and readiness
waits.

| Workload | Socket writes | All filtered calls |
| --- | ---: | ---: |
| Authenticated status | 904 → 604 | 4,055 → 3,817 |
| Large KV reads plus setup | 607 → 406 | 2,971 → 2,760 |

The trace recorded one fewer socket write per verified reply, including
the setup write. The trace reports call counts. Traced wall time was
excluded from the comparison.

All 42 server and service tests passed on both macOS and Linux. The
service client also read beyond the frame and verified authenticated
TLS closure. Server Clippy passed with warnings denied on macOS with
Rust 1.100 and the Rust 1.85 minimum.

The [raw archive](raw-results.tar.gz) contains the candidate source patch,
binary hashes, environment records, run commands, timing samples and
Linux syscall traces.

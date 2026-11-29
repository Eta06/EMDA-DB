# One completion wake per durable KV group

The experiment shares one futex epoch among contended small-write
waiters. The leader finishes publication and wakes the group once.
Waiters with completed writes can return immediately. Other waiters
recheck the queue, including when they were admitted after the
group started. Existing completion, failure and timeout predicates
remain in force. The same binary also supplies the original shared
queue condition variable and [selective per-request signals](../2026-11-29-kv-contention-gated-wait/README.md).
Both durable syncs still precede acknowledgement.

The 320 rotated cases verified 1,520,640 exact key/value pairs
on reopen. Pi 5 NVMe ext4, CPUs 0–1, SQLite 3.54.1 with WAL/FULL,
2 MiB initialized reserve and 8 MiB ceiling. All API calls were
embedded. CPU and peak RSS include setup and reopen.

| Clients | Mode | Write p50 / p95 / p99 (ms) | Mixed window (ms) | Keys/s | CPU (ms) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 3 | Shared | 0.495 / 0.644 / 0.734 | 507.261 | 5,914 | 89.5 | 3.89 |
| 3 | Selective | 0.496 / 0.529 / 0.646 | 500.310 | 5,996 | 64.7 | 3.89 |
| 3 | Broadcast | 0.489 / 0.607 / 0.930 | 510.775 | 5,873 | 73.8 | 3.70 |
| 3 | Sqlite | 0.496 / 1.196 / 1.421 | 2220.530 | 1,351 | 133.7 | 5.02 |
| 8 | Shared | 0.514 / 0.558 / 0.742 | 527.235 | 15,174 | 119.3 | 5.88 |
| 8 | Selective | 0.518 / 0.592 / 0.902 | 526.653 | 15,190 | 114.3 | 5.86 |
| 8 | Broadcast | 0.519 / 0.692 / 1.005 | 523.381 | 15,285 | 105.5 | 5.88 |
| 8 | Sqlite | 0.461 / 1.133 / 1.532 | 5416.604 | 1,477 | 300.9 | 6.66 |
| 16 | Shared | 0.589 / 0.830 / 1.562 | 636.530 | 25,136 | 227.0 | 9.08 |
| 16 | Selective | 0.558 / 0.615 / 0.701 | 571.587 | 27,992 | 198.4 | 9.09 |
| 16 | Broadcast | 0.558 / 0.772 / 1.519 | 571.845 | 27,980 | 179.4 | 9.06 |
| 16 | Sqlite | 0.462 / 1.131 / 1.528 | 10322.623 | 1,550 | 616.3 | 9.62 |

At 16 clients, broadcast reduced process CPU by 9.6% compared
with selective. Both had a 0.558 ms pooled median and finished in
about 572 ms. Broadcast raised p99 from 0.701 to 1.519 ms.
Its median was below selective in three of five paired rounds.
SQLite's median was 0.462 ms, and its full window took 10.323 s.
At eight clients, broadcast p99 rose from 0.902 to 1.005 ms
versus selective and from 0.742 ms versus shared.
Broadcast stays experimental because of the tail cost.

Three untimed syscall traces checked 1,536 additional exact
pairs. At 16 clients selective used 63 distinct completion addresses,
206 waits and 205 wake calls on those addresses. Broadcast used
one address and 52 wake calls, with 635 waits as non-completed
requests rechecked. The shared control did not use the prototype
relative-timeout futex waits. Trace counts do not represent elapsed
performance.

[All results](summary.json) include 1, 3, 8 and 16 clients,
paired deltas, read percentiles and the write-only controls.
The [raw archive](raw-results.tar.gz) contains the overlay, matrix
controller, sources hashes and traces. Apply the generator to the
selective overlay at `9e9ee0c5` and build the release example with the
[same version-pinned SQLite source](../2026-11-29-current-durable-kv/README.md).

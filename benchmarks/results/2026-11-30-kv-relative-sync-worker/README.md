# Route durable KV log synchronization relative to the caller's CPU

The prototype uses a flexible sync worker or two workers pinned
to the fixture's two CPUs. With pinned workers it sends the log
sync to the same or opposite CPU relative to the caller's CPU
at dispatch. The benchmark caller can migrate after dispatch.
The independent boundary uses the caller for its sync. Every
commit waits for both operations before publishing and acknowledging.

Pi 5 NVMe ext4 ran all modes on CPUs 0–1. The three prototype
modes used the same executable. The packed control and SQLite
3.54.1 WAL/FULL used their prior pinned binaries. SQLite's busy
timeout was 15 seconds. Nine rotated rounds at three clients
and seven at sixteen wrote and immediately read 1,000 distinct
keys per client. All **80 cases verified 695,000 exact pairs**
on reopen. Warnings-denied all-target Clippy and 52 tests passed.

At sixteen clients the opposite-CPU mode reduced the paired
write median versus packed control by 25.22 µs, with five wins
in seven rounds. Against the same executable's flexible worker,
its paired improvement was 7.85 µs with five wins. SQLite
led all seven sixteen-client medians. The opposite-CPU mode
finished each paired SQLite workload earlier.

At three clients the opposite-CPU mode improved the paired
median 6.80 µs against the flexible worker, while its pooled p99
rose from 744 to 882 µs. It led SQLite on the write median in
two of nine rounds. The opposite-worker policy still requires
a two-CPU affinity mask in this prototype. The engine retains
its existing dispatch.

| Clients | Mode | Write p50 / p95 / p99 (µs) | Read p50 / p95 / p99 (µs) | Window (ms) | Keys/s | CPU (s) | Peak RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | EMDA current | 490.74 / 566.74 / 681.15 | 1.46 / 3.19 / 6.50 | 496.59 | 6,041 | 0.066 | 3.50 |
| 3 | flexible worker | 492.59 / 577.68 / 743.96 | 1.50 / 3.15 / 6.33 | 504.47 | 5,947 | 0.065 | 3.52 |
| 3 | same CPU | 495.15 / 567.00 / 674.24 | 1.43 / 2.59 / 6.35 | 502.96 | 5,965 | 0.060 | 3.55 |
| 3 | opposite CPU | 487.65 / 558.46 / 881.59 | 1.59 / 3.15 / 5.82 | 502.45 | 5,971 | 0.069 | 3.55 |
| 3 | SQLite | 486.72 / 1209.11 / 1676.05 | 4.52 / 14.35 / 22.76 | 2,283.28 | 1,314 | 0.133 | 5.06 |
| 16 | EMDA current | 568.44 / 779.22 / 1426.27 | 1.43 / 10.26 / 36.81 | 609.99 | 26,230 | 0.222 | 6.75 |
| 16 | flexible worker | 567.83 / 736.81 / 1294.98 | 1.56 / 14.41 / 38.02 | 601.48 | 26,601 | 0.254 | 7.17 |
| 16 | same CPU | 557.35 / 625.07 / 864.89 | 1.39 / 18.02 / 34.91 | 570.68 | 28,037 | 0.186 | 7.17 |
| 16 | opposite CPU | 552.57 / 620.68 / 1024.24 | 1.37 / 9.22 / 28.30 | 569.00 | 28,119 | 0.198 | 6.83 |
| 16 | SQLite | 457.70 / 1140.05 / 1465.79 | 4.35 / 11.91 / 20.93 | 10,246.13 | 1,562 | 0.596 | 9.62 |

| Clients | Mode | Against | Write p50 wins | Write p99 wins | Completion wins | Paired p50 delta (µs) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 3 | EMDA current | SQLite | 2/9 | 8/9 | 9/9 | +24.57 |
| 3 | flexible worker | EMDA current | 4/9 | 5/9 | 5/9 | +0.69 |
| 3 | same CPU | flexible worker | 3/9 | 4/9 | 5/9 | +2.26 |
| 3 | opposite CPU | flexible worker | 6/9 | 3/9 | 4/9 | -6.80 |
| 3 | opposite CPU | same CPU | 8/9 | 4/9 | 5/9 | -9.57 |
| 3 | opposite CPU | SQLite | 2/9 | 8/9 | 9/9 | +12.78 |
| 3 | same CPU | SQLite | 2/9 | 8/9 | 9/9 | +17.89 |
| 3 | same CPU | EMDA current | 3/9 | 4/9 | 3/9 | +4.72 |
| 3 | opposite CPU | EMDA current | 5/9 | 4/9 | 5/9 | -7.81 |
| 16 | EMDA current | SQLite | 0/7 | 5/7 | 7/7 | +111.18 |
| 16 | flexible worker | EMDA current | 3/7 | 4/7 | 4/7 | +0.04 |
| 16 | same CPU | flexible worker | 3/7 | 4/7 | 4/7 | +0.24 |
| 16 | opposite CPU | flexible worker | 5/7 | 4/7 | 5/7 | -7.85 |
| 16 | opposite CPU | same CPU | 6/7 | 3/7 | 3/7 | -2.41 |
| 16 | opposite CPU | SQLite | 0/7 | 6/7 | 7/7 | +95.35 |
| 16 | same CPU | SQLite | 0/7 | 7/7 | 7/7 | +97.31 |
| 16 | same CPU | EMDA current | 4/7 | 5/7 | 5/7 | -12.96 |
| 16 | opposite CPU | EMDA current | 5/7 | 5/7 | 5/7 | -25.22 |

## Routing and error verification

AtlasServer tests pinned the caller after opening the Store.
Four cases observed the actual CPU of each fdatasync, confirmed
the configured same or opposite route and verified 260 exact
pairs on reopen. Twelve more cases held or failed either file's
sync across all three prototype modes. The held operation had to
complete before acknowledgement. An injected EIO produced an
unknown outcome and blocked operations on the same Store
instance. Those cases verified another 780 exact pairs.
These are same-boot tests.

[Verified measurements](summary.json) ·
[Raw samples, source, fault and routing evidence](raw-results.tar.gz).

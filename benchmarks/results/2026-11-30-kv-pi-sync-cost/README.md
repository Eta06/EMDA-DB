# Durable KV sync intervals on Pi 5 NVMe

The embedded fixture ran on Raspberry Pi 5 with ext4 and CPUs 0–1.
The same EMDA preallocated format waited for the log and independent
boundary. SQLite 3.54.1 used WAL/FULL and a 120-second busy timeout.
Each client wrote and immediately read 1,000 distinct keys. Three
rotated rounds at three and sixteen clients ran with and without the
probe. All 24 cases verified 228,000 exact pairs after reopening.

The probe times the real libc sync calls. An EMDA interval spans both
parallel syncs in one group. A SQLite interval measures one WAL sync.
Request medians and interval medians sample different events. Probe
bookkeeping also contributes to process RSS. CPU is available in the
[unprobed matched matrix](../2026-11-29-kv-selective-matched/README.md).

| Clients | Round | Engine | Control write p50 / p95 / p99 (ms) | Probed write p50 (ms) | Sync interval p50 (ms) | Window (s) | Keys/s | Peak RSS (MiB) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 1 | emda | 1.908 / 2.058 / 4.557 | 1.811 | 1.776 | 1.979 | 1,516 | 3.88 |
| 3 | 1 | sqlite | 2.337 / 3.986 / 4.406 | 0.518 | 0.490 | 6.706 | 447 | 5.08 |
| 3 | 2 | emda | 0.477 / 0.493 / 0.553 | 0.487 | 0.456 | 0.489 | 6,137 | 3.84 |
| 3 | 2 | sqlite | 0.565 / 1.345 / 3.702 | 0.462 | 0.450 | 2.599 | 1,154 | 5.08 |
| 3 | 3 | emda | 0.478 / 0.495 / 0.511 | 0.497 | 0.468 | 0.481 | 6,240 | 3.91 |
| 3 | 3 | sqlite | 0.525 / 1.207 / 2.355 | 0.470 | 0.457 | 2.360 | 1,271 | 5.08 |
| 16 | 1 | emda | 0.552 / 0.604 / 0.646 | 0.561 | 0.468 | 0.569 | 28,114 | 9.09 |
| 16 | 1 | sqlite | 0.460 / 1.165 / 1.515 | 0.466 | 0.453 | 10.169 | 1,573 | 10.16 |
| 16 | 2 | emda | 1.950 / 2.453 / 5.657 | 1.862 | 1.759 | 1.913 | 8,363 | 9.11 |
| 16 | 2 | sqlite | 3.520 / 4.456 / 35.311 | 1.700 | 1.680 | 60.074 | 266 | 9.62 |
| 16 | 3 | emda | 1.837 / 2.040 / 2.111 | 1.993 | 1.869 | 1.865 | 8,580 | 9.03 |
| 16 | 3 | sqlite | 3.626 / 4.326 / 35.371 | 3.749 | 3.720 | 61.976 | 258 | 10.12 |


In the fastest sixteen-client round, the median EMDA sync pair
spanned 0.468 ms and the median SQLite WAL sync took 0.453 ms.
The control write medians for those two cases were 0.552 and
0.460 ms. Across the three sixteen-client runs the EMDA median
log-start lag was 3.2–5.1 µs. The other rounds covered much slower
storage conditions. Observed sync intervals explain much of the
variation, and group queueing still contributes to request time.

[Summary](summary.json) records all timing and resource fields.
The [raw archive](raw-results.tar.gz) contains the probe, invocation,
and every measured sample. This diagnostic uses its own lock wait
and paired controls. The unprobed original latency targets retain
their pinned conditions.

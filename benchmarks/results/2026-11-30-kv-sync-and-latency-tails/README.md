# Durable KV syncs and extreme write latency

The untraced samples come from the
[75-case AtlasServer comparison](../2026-11-30-kv-atlas-matched/README.md).
These numbers use the embedded EMDA control and SQLite WAL/FULL.
Each connection durably wrote and immediately read 1,000 distinct keys.
The first table shows pooled percentiles and the median per-round share
of all client write time accounted for by the slowest one percent.
Client write times overlap, so the share describes cumulative time
across clients.

| Clients | Engine | Write p50 / p99 (ms) | Write p99.9 / p99.99 (ms) | Slowest 1% share |
| ---: | --- | ---: | ---: | ---: |
| 1 | emda | 0.397 / 0.606 | 1.006 / 1.775 | 1.6% |
| 1 | sqlite | 0.754 / 1.405 | 3.191 / 38.577 | 3.5% |
| 3 | emda | 0.444 / 0.654 | 1.017 / 2.492 | 1.9% |
| 3 | sqlite | 0.308 / 0.982 | 3.608 / 1131.535 | 59.4% |
| 16 | emda | 0.668 / 1.628 | 2.700 / 9.262 | 2.9% |
| 16 | sqlite | 0.359 / 1.311 | 931.486 / 6939.391 | 90.4% |


## Independent syscall traces

A separate traced fixture used 128 requests per client with the same
binary fingerprints and durability settings on AtlasServer. Six
traced cases verified 5,120 exact key/value pairs after reopening.
Counts include setup and verification where those phases call a
traced syscall. Tracing changes scheduling and these samples were
excluded from the latency table.

| Clients | EMDA log / boundary data syncs | EMDA paired syncs overlapping | Median log start lag (µs) | SQLite WAL full syncs | SQLite sleeps |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 128 / 128 | 128/128 | 17.2 | 131 | 0 |
| 3 | 143 / 143 | 143/143 | 16.9 | 387 | 28 |
| 16 | 225 / 225 | 225/225 | 19.1 | 2184 | 1367 |

The SQLite worker traces show the millisecond sleeps used by the
pinned amalgamation's default busy callback during lock contention.
The extreme untraced percentiles explain how a low request median
coexists with a longer completion window. Both outcomes remain
separate measurements. All observed EMDA sync pairs overlapped, with
the background log sync starting about 17–19 µs after the boundary
at the median. That attribution is a measured scheduling interval
under tracing and does not establish an end-to-end saving.

[Summary](summary.json) and the [raw archive](raw-results.tar.gz)
include counts, trace commands, raw syscall traces and analysis scripts.
The [AydinServer follow-up](../2026-11-30-kv-aydinsync-cost/README.md)
measures sync-call durations with libc interposition and separate controls.

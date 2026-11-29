# Concurrent Python SQL reads across workers

A macOS client queried two and then three independent EMDA-DB workers
on AtlasServer, AydinServer and Raspberry Pi 5. The two-worker layout
used AtlasServer and AydinServer. The same release workers and
loopback SSH forwards carried hybrid TLS in both variants. Each worker
held one durable SQL row with a distinct expected value.

Four alternating pairs per layout ran 20 timed reads per variant.
Each task returned all local results in partition order. All 320 timed
reads matched both the expected columns and rows. Figures are pooled
p50 and p95 in milliseconds across 80 reads per cell.

| Partitions | Serial p50 / p95 (ms) | Concurrent p50 / p95 (ms) | Median reduction |
| ---: | ---: | ---: | ---: |
| 2 | 148.35 / 184.49 | 131.16 / 132.59 | 11.6% |
| 3 | 152.64 / 162.10 | 131.10 / 132.15 | 14.1% |

The Python client keeps up to four reads in flight and uses the same
deadline for each. Results are admitted against the cumulative response
budget in partition order. The live test rejected a write through the
read-only path, a response exceeding the byte cap, and a call after
disconnecting one partition. A direct read from another partition
succeeded after the disconnect. The scheduling test confirmed that
a cap failure starts no reads beyond the initial four.

This comparison measures end-to-end latency for one caller over the
tested relay paths. It records neither process CPU nor memory. Both
SDK variants used the TCP socket optimization already on main.

The [raw archive](raw-results.tar.gz) includes the samples, SDK patch,
fixture, source and binary identities and table validator.

## Multi-caller throughput and resource use

The same three-worker topology ran on AtlasServer, AydinServer and
Raspberry Pi 5. Each worker allowed 16 concurrent project operations
and 32 connections. The client used hybrid TLS over the same loopback
SSH relay paths. Every worker returned its own expected row and
column list.

Four rounds alternated the client variants and reversed the order of
one, four and twelve callers. Each caller made 16 complete three-worker
reads, sharing one route with the other callers in its process.
Each timed case launched a fresh Python process and warmed the route
with one verified read. The benchmark checked every returned row and
column in partition order.

Throughput is the median complete calls per second across four runs.
Each call issues three SQL reads. Latency is the pooled p50 and p95.
Client CPU is timed process CPU per complete call. Client RSS is the
process high-water mark. Worker CPU sums the three process counters
sampled around each case and includes the untimed warm-up and usage
requests. Neither CPU measurement includes the SSH relay processes.

| Callers | SDK | Calls/s | p50 / p95 (ms) | Client CPU (ms/call) | Client peak RSS (MiB) | Worker CPU (ms/call) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | serial | 6.48 | 154.61 / 157.16 | 6.244 | 24.52 | 2.454 |
| 1 | parallel | 7.62 | 131.30 / 132.68 | 7.442 | 24.97 | 2.466 |
| 4 | serial | 24.89 | 159.31 / 165.55 | 4.693 | 25.13 | 2.079 |
| 4 | parallel | 30.30 | 131.28 / 133.77 | 6.170 | 26.26 | 2.090 |
| 12 | serial | 74.59 | 158.69 / 168.60 | 4.846 | 26.36 | 1.975 |
| 12 | parallel | 90.78 | 131.43 / 136.44 | 4.926 | 29.12 | 1.910 |

All 2,176 timed calls returned the expected ordered results. With
twelve callers, concurrent reads delivered 21.7% more complete calls/s.
Client CPU rose by 0.080 ms/call. Peak client RSS rose by 2.76 MiB.
Summed worker CPU had similar medians. The test compares one client
host and one three-worker topology up to twelve callers.

The [multi-caller archive](multi-caller-results.tar.gz) includes all
samples, runtime identities, worker resource snapshots and the exact
fixture. The initial setup attempt stopped before timing because the
launcher tried to encode a certificate path as a JSON object. The
measured fixture passes paths as strings.

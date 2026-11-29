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

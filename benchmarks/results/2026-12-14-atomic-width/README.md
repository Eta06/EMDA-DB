# Durable atomic inserts at 16 and 64 keys per request

With 1 KiB values ready to send, economy delivered a median 29,714
keys/s at width 64. The median of five paired speedups was 2.90×.
Combined write-loop CPU fell from 36.63 to 18.59 µs/key by median.
Request p50 rose from 1.49 to 2.01 ms. Ordinary also gained throughput
in every pair, with p50 rising from 1.39 to 2.32 ms. Choose the larger
group only when one shared commit and its latency suit the application.

Both EMDA profiles led PostgreSQL at width 64 in each round. Redis
and embedded SQLite had higher median rates. At width 16 PostgreSQL
had the highest median network rate. The ranges overlap in several
comparisons. These results apply to the tested drivers and deployments.

| Deployment | Width | Keys/s | Range | p50 µs | p99 µs | Client µs/key | Server µs/key | Total µs/key |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| sqlite | 16 | 19,033 | 15,970–19,922 | 552 | 2,702 | 13.99 | — | 13.99 |
| sqlite | 64 | 45,011 | 42,909–48,672 | 1,357 | 8,723 | 8.99 | — | 8.99 |
| ordinary | 16 | 10,948 | 9,507–11,165 | 1,394 | 2,977 | 16.14 | 19.29 | 35.43 |
| ordinary | 64 | 26,130 | 25,165–29,378 | 2,324 | 3,916 | 9.42 | 12.87 | 22.08 |
| postgres | 16 | 11,503 | 10,565–13,867 | 1,237 | 2,389 | 13.39 | 43.19 | 56.59 |
| postgres | 64 | 14,025 | 13,033–16,421 | 4,043 | 25,376 | 14.16 | 45.10 | 60.39 |
| economy | 16 | 10,407 | 7,074–11,436 | 1,490 | 3,030 | 16.94 | 19.74 | 36.63 |
| economy | 64 | 29,714 | 25,787–36,620 | 2,013 | 3,325 | 8.51 | 10.27 | 18.59 |
| redis | 16 | 10,355 | 9,747–11,809 | 1,441 | 3,306 | 17.98 | 15.77 | 33.75 |
| redis | 64 | 32,848 | 30,979–34,305 | 1,840 | 3,421 | 8.76 | 7.23 | 15.89 |

Median paired rate ratio and wins for width 64 over 16, sqlite 2.48x (5/5), ordinary 2.55x (5/5), postgres 1.26x (5/5), economy 2.90x (5/5), redis 3.16x (5/5).

EMDA server SHA-256 `d883f5718098e72d708974220149f821e1f390d7eeba79a2e814709b419701d9`.

## Scope

Atlas Linux x86-64, development revision `1a484b43`. One synchronous
Python client wrote 4,096 new keys in 256 or 64 atomic requests after
one untimed warmup request on distinct keys. Each run used fresh storage.
A new connection checked all values, including warmup, after timing.
All 204,800 timed and 2,000 warmup values matched. No cgroup OOM was
reported. This measures live readback. Crash recovery is a separate test.

Rows show medians across launches. Range is min–max throughput.
A width-64 trial's nearest-rank p99 is its maximum. CPU totals are
medians of per-trial sums sampled around the write loop. They exclude
setup and verification. Timings include driver encoding and transport
but exclude waiting to fill a group. Each deployment occupied each
position once. The width order alternated by round, with 16 first in
three rounds. Neighbour order, shared-host contention and filesystem
cache effects remain possible sources of bias.

Same [durability and transport settings](../2026-12-14-atomic-comparison/#what-was-measured)
as the earlier comparison. EMDA uses hybrid TLS, Redis and PostgreSQL
use loopback TCP, SQLite runs in process. Each network server and client
gets 2 CPUs and 512 MiB each. SQLite shares 4 CPUs and 1 GiB with its
client. Standalone MongoDB lacks multi-document transactions in this lab.

## Reproduction

Copy trials.sh and review.py here into the root of a disposable
`1a484b43` checkout on Linux with the pinned Docker images cached.
Run from that root with the order log redirected as shown.

```sh
set -e
base=benchmarks/results/2026-12-14-atomic-comparison
mkdir drivers
sh "$base/drivers.sh"
sh "$base/build.sh"
sh trials.sh >order.log
python3 review.py
```

To review the recorded run, copy trials.tar.gz, archive.sha256 and
review.py to an empty directory and run

```sh
set -e
sha256sum -c archive.sha256
tar xzf trials.tar.gz
sha256sum -c trial.sha256
python3 review.py
```

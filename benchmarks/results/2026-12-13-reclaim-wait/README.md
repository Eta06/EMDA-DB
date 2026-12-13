# Waiting for an active economy reclaim

AtlasServer, Linux x86-64. The same release-mode executable ran both policies in
ABBA order. A left the setting absent. B set `economy_reclaim_wait_ms` to 250.
An ordinary control ran last without reclaim. This short run measures availability
and latency during frequent maintenance. It does not qualify endurance.

Six independent hybrid TLS workers exercised two lanes each of KV, documents
and SQL. Each model had 2,048 positions. The driver slept 10 ms on a busy
reply and continued without resubmitting the operation. Different refusals
therefore change subsequent work. Each load included eight two-second intervals
plus maintenance time. The server container had two CPUs, no swap and a 64 MiB
economy or 512 MiB ordinary limit. Peaks include file cache. The Python driver
ran separately on the private container network.

## Results

| Trial | Busy KV/doc/SQL | Completed/s | p99 | Max | Peak MiB | Reclaim median/max ms |
|---|---|---:|---:|---:|---:|---:|
| A1 | 92/95/90 | 1,438 | 17.51 | 34.89 | 9.37 | 58.05/86.07 |
| B1 | 0/0/6 | 1,487 | 14.71 | 68.06 | 7.62 | 54.84/60.81 |
| B2 | 0/0/3 | 1,646 | 16.55 | 79.20 | 7.65 | 49.77/76.99 |
| A2 | 80/82/80 | 1,625 | 13.45 | 22.64 | 7.59 | 51.34/59.09 |
| Ordinary | 0/0/0 | 2,971 | 7.13 | 15.00 | 8.80 | — |

Busy fell from 519/50,987 attempts (1.018%) to 9/51,521 (0.017%).
The remaining refusals were SQL requests. The separate SQL admission queue
can still time out before storage admission. The logs do not attribute those
nine refusals to a particular queue. The longest successful request increased
from 34.89 to 79.20 ms. Two pairs on a small working set cannot establish a
throughput gain or predict behavior during a multi-second reclaim. Waiting
remains opt-in and occupies connection and admission slots.

Rates count completed reads and writes per elapsed load second. Latencies
are the highest individual successful lane/action p99 and maximum, in ms.
Busy counts are split by KV, document and SQL. Each economy run requested
eight zero-grant reclaims. The verifier checks worker progress, cgroups,
reclaim accounting and the exact state model for 6,144 positions after load
and again after a clean restart.

## Reproduction

Use a fresh private Linux directory on disk with Docker, cgroup v2, and the
pinned images already cached. Export this revision's Cargo.toml, Cargo.lock,
src, examples, tests/fixtures, scripts/benchmarks/kv_competitors and sdk/python
there. Copy build.sh and run.sh here to that directory's root, then execute
`sh build.sh` and `sh run.sh`. Compare the emitted hashes. To check the archived
data from the repository root run
`python3 -B benchmarks/results/2026-12-13-reclaim-wait/analyze.py`.
For a fresh build use a separate copy of this results directory in the checkout
with its own reports and binary.sha256 containing the new executable digest.

The Linux build used f12f27cf with the server and driver changes in this
revision. Later unit tests and offline verifier edits do not affect the server.
SHA-256 digests follow in order for project.rs, soak.py and the Linux executable.

```
f46c8d9da27cc10bd043c46a5ec61c86c3f91e03161614839a3a9e708d1f1ed5
ff9ada34ae03856468a0d1f7285591c2cba0650195369747fe87556f29375bb5
5d69e0a957b01f47e1f9071b86c2c980644e5188bea125e638d0faea5a788d4f
```

## Conditional writes

On macOS arm64 with the debug server (server,packed-sql), Python 3.15.2 and
OpenSSL 4.1.0, race.py released eight scoped writers after observing a transition
with a 500 ms wait configured. Every round produced one winner and seven
conflicts. All six winners and 128 existing 8 KiB values matched after restart.
Some requests may have arrived after reclaim. This timing-sensitive probe
does not establish that every writer waited or test physical power loss.

```sh
EMDA_SERVER="$CARGO_TARGET_DIR/debug/emda-server" PYTHONPATH="$PWD/sdk/python" \
  python3.15 -B benchmarks/results/2026-12-13-reclaim-wait/race.py
```

# CPU per key for atomic inserts

Both EMDA profiles used less write-loop CPU per key than PostgreSQL
and more than Redis and embedded SQLite at both sizes. This changes
the Redis comparison from the earlier whole-trial measurement.
All 102,400 timed keys and 800 warmup keys matched on readback.

At 64 B economy used 45% less combined CPU than PostgreSQL but
processed 18% fewer keys per second. At 4 KiB economy used 34% less CPU
and had 6% higher median throughput with overlapping ranges.
Redis processed 22% more keys per second than economy at 4 KiB.
Both sides contribute to the gap. Driver CPU rose from 12.36 to 29.39
µs/key on economy and server CPU rose from 12.72 to 38.90 µs/key.
The counters cannot separate serialization, encryption and storage costs.

| Bytes | Deployment | Keys/s | Range | p50 µs | p99 µs | Driver µs/key | Server µs/key | Combined µs/key |
|---:|---|---:|---|---:|---:|---:|---:|---:|
| 64 | sqlite | 12,721 | 9,985–15,529 | 1,198 | 2,171 | 12.30 | — | 12.30 |
| 64 | ordinary | 11,923 | 11,196–12,970 | 1,290 | 2,255 | 12.47 | 12.49 | 25.30 |
| 64 | postgres | 14,946 | 12,727–16,033 | 1,060 | 1,816 | 10.65 | 34.79 | 45.34 |
| 64 | economy | 12,184 | 11,267–12,545 | 1,239 | 2,427 | 12.36 | 12.72 | 25.11 |
| 64 | redis | 12,340 | 9,780–14,744 | 1,226 | 2,621 | 12.25 | 9.71 | 21.96 |
| 4096 | sqlite | 15,842 | 14,836–16,338 | 699 | 8,368 | 21.98 | — | 21.98 |
| 4096 | ordinary | 8,304 | 5,264–8,907 | 1,887 | 3,090 | 30.59 | 39.61 | 70.92 |
| 4096 | postgres | 7,543 | 6,560–9,195 | 1,829 | 3,246 | 17.26 | 87.32 | 102.88 |
| 4096 | economy | 8,004 | 6,256–9,593 | 1,905 | 2,926 | 29.39 | 38.90 | 67.92 |
| 4096 | redis | 9,785 | 9,443–10,745 | 1,572 | 2,482 | 21.55 | 22.44 | 43.34 |

EMDA server SHA-256 `1e6e5cea3aa31553900c7bf5df143658305d558b4694c419c4fd0b8a3eb5e766`.

## Scope and reproduction

Linux x86-64, release build of c8467749. The prior
[atomic comparison](../2026-12-14-atomic-comparison/) recorded CPU across
setup, load and verification. Here the driver samples cgroup v2 CPU
immediately outside the write timer, after one warmup group and before
closing the connection and reading all rows back. Each trial inserts
2,048 new keys using 128 synchronous groups of 16. Each table row
summarizes five trials with rotated engine order. The combined column
takes the median of per-trial sums. SQLite runs inside the driver.
Server and driver each get two CPUs and 512 MiB with no extra swap,
or four CPUs and 1 GiB total for embedded SQLite.

CPU time includes driver serialization, TLS for EMDA, sampling overhead
and any concurrent work in each cgroup. Delayed background work outside
the window is excluded. CPU time cannot price disk, storage capacity or
network services. The deployment transports and storage paths differ.
Standalone MongoDB lacks the multi-document transaction required here.
Request p99 is the second slowest group of 128 in each trial.
Readback checks live data and does not test crash durability.

Use a fresh Linux checkout containing this report with the pinned images
available. The build and driver installation require network access.
From the checkout root run

```sh
set -e
e=benchmarks/results/2026-12-14-atomic-cpu
base=benchmarks/results/2026-12-14-atomic-comparison
sha256sum -c "$e/source.sha256"
mkdir drivers
sh "$base/drivers.sh"
sh "$base/build.sh"
sh "$base/trials.sh" >order.log
python3 "$e/review.py"
```

To verify the [archived trials](trials.tar.gz), copy the archive,
archive.sha256 and review.py into an empty directory and run

```sh
sha256sum -c archive.sha256
tar xzf trials.tar.gz
sha256sum -c trial.sha256
python3 review.py
```

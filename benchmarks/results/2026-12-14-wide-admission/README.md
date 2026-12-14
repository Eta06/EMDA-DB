# Mixed economy traffic with 64-key probes during maintenance

The two 250 ms waits reduced busy replies in every adjacent pair. Keep
them opt-in. Median completions per second fell 3.6% and the worst
successful bucket p99 increased by 8.1% across the trial medians.
One wait trial saw a successful document update take 896 ms. Even
the longest reclaim in that trial took only 40 ms. These measurements
cannot identify the cause of that delay.

| Across four fresh starts per arm | Default | Both waits at 250 ms |
|---|---:|---:|
| Completed operations, total | 1,097,738 | 1,061,942 |
| Busy replies, total | 526 | 3 |
| Busy as percent of attempts | 0.04789% | 0.00028% |
| Median completions/s | 9,068 | 8,742 |
| Median worst bucket p99, ms | 1.911 | 2.066 |
| Median server CPU µs per completion | 42.16 | 42.30 |
| Median server cgroup peak, MiB | 15.28 | 14.53 |

The three refusals with waits were SQL statement queue expirations.
Defaults give statements and transactions 50 ms for admission and
requests zero wait for reclaim. Both settings changed together.
Six TLS lanes used disjoint key ranges for KV, documents and SQL.
A busy reply pauses the caller for 10 ms, changing subsequent traffic.
The slowest p99 is the largest individual lane/action p99 excluding busy.
Each trial ran six five-second cycles plus maintenance. The server
had two CPUs, two glibc arenas, 64 MiB including file cache and no
additional swap. CPU includes seeding, probes, reclaim and readback.
Completion counts cover the six lanes only.

All 48 reclaims completed. Each cycle checked a fresh 64-key batch
immediately after writing and again after reclaim. Each trial also
checked the last batch and 24,576 model positions at the end and
after clean restart. Neither phase recorded an OOM. These short runs
use an unsigned Linux arm64 guest build. They cannot establish a
performance ranking on physical storage or replace hourly qualification.

## Reproduction

Use a disposable Linux arm64 checkout of
`161eba373da5e468f7bb00ba6e4c2d619476da58` on disk with Docker,
the Python image pinned in [review.py](review.py) cached, Python 3
and OpenSSL. The guest used Linux 7.3.0-10-generic and Rust 1.100.0.
Copy [run.sh](run.sh) to the checkout root. The server digest and
trial order are in [order.log](order.log).

```sh
cargo build --offline --locked --release --features server,packed-sql --bin emda-server
sh run.sh >order.log
```

To audit the archived runs, from this directory in the evidence checkout run

```sh
shasum -a 256 -c SHA256SUMS
shasum -a 256 -c timing.sha256
python3 -B review.py
```

## Harbor handoff and TLS

Before the comparison, the same executable passed the [56 mandatory
tests](gate.log) and [ten additional repetitions](repeat.log) of the
single-slot lost-claim scenario. Run each command from the build checkout
inside the same Python image, with container networking disabled and
the server, scripts, sdk/python and deploy/harbor mounted read-only as
in the [release workflow](../../../.github/workflows/release.yml).

```sh
export EMDA_SERVER=/server
python -B -W error -m scripts.check_packaged_tls
python -B -W error -m unittest scripts.tests.test_harbor_transfer_drill.SingleSlotTest
```

Each profile ran a pending read through ingress while a concurrent
batch received `busy`. Routing errors in the logs accompany the
injected loss. Both workers were checked directly after transfer.
The local provider cannot establish physical cross-host fencing.

## Follow-up with per-action timing

[Three diagnostic runs](timed.sh) used the same server and the driver
from `cc9cda38`. Use the earlier build directory with its empty work
directory and replace soak.py and verify_soak.py with those revisions.
Run `sh timed.sh`. These three runs are excluded from the comparison.

| Profile | Longest successful worker call | Duration | Overlapped a reclaim |
|---|---|---:|---|
| Ordinary, 512 MiB | KV insert | 163.892 ms | No reclaims |
| Economy, defaults | KV update | 76.355 ms | No |
| Economy, 250 ms waits | Document update | 68.004 ms | No |

On defaults the longest busy calls on both KV and both document lanes
overlapped reclaim. With waits, nine successful lane/action maxima did.
The longest successful call in each trial fell outside all reclaim
intervals. This identifies where to investigate delays. It does not
explain the earlier 896 ms sample or exclude effects after reclaim.

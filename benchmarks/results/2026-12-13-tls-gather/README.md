# Adaptive grouping of concurrent TLS writes on Linux

**Decision: retain the current defaults.** With four continuous writers,
gathering reduced sync counts and median latency. Economy p99 increased
47.8% in the longer PUT run. That exceeds the 10% regression limit.
Across the four adjacent pairs, economy PUT p99 increased in three.
The short trial had shown the opposite direction. A single machine and
four pairs cannot separate scheduler and disk noise from wait policy.

| 4 writers, 4,096 requests per trial | Ops/s control → gather | Syncs per trial | p50 µs | p99 µs |
| --- | ---: | ---: | ---: | ---: |
| Economy 64 B PUT | 2,301 → 2,846 | 2049.5 → 1224.5 | 1705 → 1156 | 2709 → 4003 |
| Ordinary 64 B PUT | 1,981 → 2,679 | 2025 → 1260 | 1977 → 1242 | 3302 → 3185 |
| Economy 4 KiB PUT/delete | 1,878 → 2,236 | 2050 → 1387 | 2043 → 1431 | 3402 → 3440 |
| Ordinary 4 KiB PUT/delete | 1,594 → 2,034 | 2049 → 1508.5 | 2348 → 1500 | 4798 → 3635 |

All 72 trials together executed 200,704 writes and verified 184,384
final key states after restart. The driver checks the last state only
when a DELETE supersedes a PUT. Smoke trials used 512 operations,
the first pilot 2,048 and repeats 4,096. Single writers never waited
and had one sync per write, yet their pilot throughput varied by
5.8–8.6% between arms. Sporadic traffic gained only 1.4–2.1%.
Ordinary 4 KiB p99 rose 17.6% in the pilot before falling in the repeat.
Keep these runs separate. Before considering an ordinary-only policy,
measure mixed GET/write traffic and bursts, CPU and memory costs, and
repeat Linux crash and sync fault tests with the policy enabled.

## Experiment

The [sync trace](../2026-12-13-tls-sync/) found about two records per
sync with four writers. This experiment asks if the leader should wait
briefly for other clients to submit their next writes. The experimental
patch caps the wait at the smaller of 300 µs and one third of the smoothed
sync time. It backs off when too few writers return. Ordinary replaces
its short Linux collection sleep in the experimental arm. Economy gathers
before entering the writer gate.

The probe is confined to this directory. Both arms use the same instrumented
Linux x86-64 executable, with EMDA_PROBE_GROUP_GATHER set to 0 or 1.
The control includes instrumentation. The 10 focused gathering tests
passed. No fault campaign or power cut was performed with this binary.

The pilot uses one ABBA cycle per cell. Repeats use two cycles. The table reports
medians, including the median of trial p99s. Each trial starts a fresh
project with two server CPUs, 512 MiB RAM without swap and two client
CPUs. Clients use separate processes and persistent loopback TLS sessions.
The client clock starts after setup. The sporadic workload adds deterministic
exponential pauses averaging 1 ms to wall time, outside request latency.
The delete workload replaces every fifth PUT with a DELETE of its preceding
key. After idle close and a clean restart the client compares the final
state of every distinct key, including absences. It cannot check the
intermediate value of a subsequently deleted key.

## Reproduction

On a disposable Linux host with a disk-backed scratch directory and the
images pinned in the driver available locally, run from the repository root.

```sh
set -eu
lab=$(mktemp -d /var/tmp/emda-gather.XXXXXXXX)
git archive 64810519 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python scripts/tests/fixtures | tar -x -C "$lab"
cp benchmarks/results/2026-12-13-tls-gather/{gather.patch.gz,gather_ab.py,run-pilot.sh,analyze.py} "$lab/"
cd "$lab"
gzip -d gather.patch.gz
patch -p1 < gather.patch
mkdir work
docker run --rm --pull=never --cpus=2 -v "$PWD:/lab" -w /lab \
  -e CARGO_HOME=/lab/cargo -e CARGO_INCREMENTAL=0 -e CARGO_PROFILE_TEST_DEBUG=0 \
  rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 sh -ec '
  cargo build --release -j2 --locked --features server,packed-sql --bin emda-server
  cargo test --locked -j2 --lib gather'
cp target/release/emda-server server
sh run-pilot.sh
python3 analyze.py
```

The original server SHA-256 was
`40aeba36a389e9d87a692a2e67854ea3b9395cbd600ad41091832afde91ab882`.
Use `python3 analyze.py` in this result directory to replay the summary
without rebuilding or contacting any services.

The [ordinary mixed traffic follow-up](mixed/README.md) also rejected
the probe after steady throughput and burst write p99 regressed.

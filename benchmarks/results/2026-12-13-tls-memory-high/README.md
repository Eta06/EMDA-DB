# CPU quota and memory pressure during concurrent economy TLS requests

Keep the 60 MiB threshold. It reduced the median load peak by about
3.5 MiB at both CPU quotas and brought the median timed memory.max event
count down from 210–213 to zero. This cost about 8 MiB more physical reads
per process including startup. At one CPU the threshold reduced the number
of GETs over 5 ms in every round. Four short trials per arm do not establish
a general latency or capacity guarantee.

| Arm | CPUs | high MiB | Load peak MiB | Read MiB | Wall s | GET p99 ms | GET max ms | PUT p99 ms | GETs >5 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A | 2 | off | 64.002 | 206.4 | 1.653 | 1.111 | 4.27 | 2.782 | 1 |
| B | 2 | 60 | 60.477 | 214.4 | 1.602 | 1.031 | 4.67 | 2.650 | 4 |
| C | 1 | 60 | 60.484 | 214.3 | 1.610 | 1.013 | 9.62 | 2.690 | 29 |
| D | 1 | off | 64.000 | 206.5 | 1.726 | 1.273 | 12.55 | 3.052 | 68 |

Medians of four per-process measurements, including the median of maxima.
The final column totals 48,000 calls per arm. The strict peak check **failed**
for A in trials 6 and 13 (zero-based), by 8 and 4 KiB respectively. The
other 14 trials passed. All 192,000 GETs and 9,600 restarted receipt checks
matched, with no OOM events. Maximum values for anon, file and kernel are
sampled separately and cannot be added to infer a simultaneous peak.

At C, 2,512 of 48,000 GETs intersected sampling intervals reporting an
increase in throttled CPU time, including all 29 GETs above 5 ms. At D,
2,405 intersected, including 54 of 68 above 5 ms. Neither two-CPU arm
reported throttling. Accounting is delayed and longer calls are likelier
to intersect intervals, so this association alone cannot assign cause.

## Quota period follow-up

A separate CEECECCE run compared 100 ms (C) with 10 ms (E) at equal
one-CPU quota and 60 MiB high. Each adjacent pair contains both policies.
All 96,000 reads and 4,800 receipts matched with no peak violations or OOMs.
The shorter period lowered the maximum GET and PUT in all four pairs
(median maxima 11.18 → 8.90 ms and 10.54 → 7.97 ms), but **raised GET p99
in all four** (1.139 → 1.473 ms). PUT p99 fell in three pairs (3.329 →
3.139 ms). Median wall time was 1.734 vs 1.758 s. Keep the existing unit
settings. The control alone varied from 29 to 76 slow GETs between series.
Do not pool these series or infer sustained-load performance from them.

## Verify archived results

From this directory, use the SHA-256 of the tested server (identical to the
changed binary in the preceding TLS series). The first command deliberately
exits nonzero on trial 6. Run the next command separately to describe all
trials while printing both failures.

```sh
sha=c2b4151eedf7129f15c7dcb85b15dd00e27fa2f594552d3f3d545309d7395fcd
python3 -B summarize.py results.jsonl.gz "$sha"
python3 -B summarize.py results.jsonl.gz "$sha" --report-overages
python3 -B summarize.py period.jsonl.gz "$sha" --period
python3 -B test_summary.py
```

## Method

One Linux x86-64 host (Atlas, shared), one release binary built from
`11e7c2e8`, four balanced rounds (ABDC, BCAD, CDBA, DACB). Each arm appears
once in each position. Each directed transition occurs once within rounds.
The four policies cross one or two CPUs of quota per 100 ms period with
either a 60 MiB memory.high threshold or no threshold. C matches the
[worker unit](../../../deploy/systemd/emda-server-economy@.service) resource
settings. All servers run with 64 MiB memory.max, zero swap, two malloc
arenas, 48 tasks and 512 file descriptors. Docker runs the single-project
server directly. This excludes ingress, systemd startup and client memory.

Each trial starts with an evicted copy of the same rebuilt million-key
fixture. A separate SDK container shares the server's isolated loopback.
The [previous client](../2026-12-13-tls-point-concurrency/client.py) runs
600 synchronized rounds of five GETs per reader (four readers) and one
durable PUT on persistent TLS sessions. The only client change exports the
monotonic origin. The client checks the values and a fresh process verifies
all receipts after clean shutdown. This measures contention with unrelated
keys, not a crash or power cut. Latencies include client scheduling and TLS.
Workload time excludes setup and reopening.

The sampler starts after READY. Each row records relative ns, anon/file/kernel
bytes, high/max events, throttled periods, throttled µs and CPU usage µs.
Load timestamps are relative to the timed workload, restart timestamps to
the first sample. Timed counter differences use the first and last samples
inside the workload, so they can miss boundary events. Sampling roughly
every 10 ms can miss spikes. The cgroup peak and process read counters
include startup up to the post-client measurement before server shutdown.

## Reproduce

Use a private disposable Linux host with systemd Docker scopes, cgroup v2,
write access to the test scope, OpenSSL and the pinned Docker images
already available (see build.sh, run.py and pages.py). From the repository
root, in Bash with errexit and pipefail enabled, run

```sh
lab=$(mktemp -d)
out=benchmarks/results/2026-12-13-tls-memory-high
prev=benchmarks/results/2026-12-13-tls-point-concurrency
git archive 11e7c2e8 Cargo.toml Cargo.lock src examples tests/fixtures sdk/python/emda_db.py | tar -xf - -C "$lab"
cp "$out"/{build.sh,prepare.rs,measure.py,summarize.py} "$lab/"
cp "$prev"/{run.py,client.py,analyze.py} benchmarks/results/2026-12-13-page-groups/pages.py "$lab/"
cd "$lab"
sh build.sh
python3 -B run.py prepare
python3 -B run.py stage
python3 -B measure.py smoke >smoke.jsonl
python3 -B measure.py run >results.jsonl
python3 -B measure.py period >period.jsonl
python3 -B summarize.py period.jsonl "$(sha256sum seed | cut -d" " -f1)" --period
python3 -B summarize.py results.jsonl "$(sha256sum seed | cut -d' ' -f1)"
```

Remove the private lab after saving the reports. The smoke trial is excluded.

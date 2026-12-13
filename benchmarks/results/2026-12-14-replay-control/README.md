# Isolate economy replay latency at 64 MiB

Keep the adjacent lookup for ordered small values. The earlier large-value
p99 regression did not repeat consistently. The 4 KiB publication stall
remains a release risk. In the adjacent arm, replay alone took a median
153 ms out of a median 171 ms triggering request. Target the large
verified log walk before changing search again.

Both series passed all 80 restart checks (1,310,720 exact values and
81,920 timed writes of 16 keys each). Neither series recorded an OOM.
Only the 4 KiB trials hit the shared memory limit.

| Value | Metric | A median | B median | Median paired change | B lower |
|---|---|---:|---:|---:|---:|
| 64 B | Replay ms | 8.77 | 4.47 | −48.77% | 16/16 |
| 64 B | Publication request ms | 24.41 | 20.27 | −19.36% | 13/16 |
| 64 B | Publication request CPU ms | 18.62 | 14.37 | −26.35% | 15/16 |
| 64 B | Request p99 ms | 2.66 | 2.85 | +2.32% | 6/16 |
| 4 KiB | Replay ms | 155.78 | 152.84 | +1.79% | 11/24 |
| 4 KiB | Publication request ms | 175.82 | 170.85 | +0.42% | 12/24 |
| 4 KiB | Publication request CPU ms | 148.97 | 144.09 | −5.14% | 17/24 |
| 4 KiB | Request p99 ms | 4.22 | 3.66 | +2.39% | 12/24 |

Each change is the median of 100 × (B/A − 1) within matched pairs.
Independent column medians can move in the opposite direction. P99
uses nearest rank within a process. One stall rarely changes that rank
by more than a single sample. Timed key throughput changed by −1.70%
at 64 B and −1.10% at 4 KiB by median pair. The narrow replay gain
does not establish a throughput improvement.

| 4 KiB median paired change | Forward | Reverse | Combined |
|---|---:|---:|---:|
| Before publication, request p99 | +21.07% | −14.29% | −0.20% |
| Whole write loop, request p99 | +18.31% | −12.65% | +2.39% |
| Publication request | +3.83% | −3.37% | +0.42% |

Both p99 swings were already present before the switch was read.
The host and cgroup I/O pressure varied between runs. These data cannot
identify a single cause of that variation or guarantee equivalent tails
on a dedicated host. Repeat on the pinned release candidate.

## What changed in this trial

The [previous comparison](../2026-12-14-delta-publish/) used two executables
and four pairs at 64 MiB. It found a 17.3% increase in median request
p99 for 4 KiB values. The changed code runs once per 1,024 requests in
this workload. Comparing the first 1,016 requests separately lets us
see shifts before either arm reaches that code.

One instrumented release build from `5961c6ea` serves both arms. The
probe reads its switch inside overlay verification, after allocating the
sorted slots. A goes straight to binary search. B tries the adjacent slot
and compares the entire key first. The probe counts matches and measures
the walk including digest and record checks, excluding the final slot
check and publication I/O. Both arms emit one timing line after the walk.
The request latency includes that diagnostic. No probe code ships.

Each pair has two fresh processes and projects. One persistent Python
TLS session warms up with a key sorting last, then inserts 16,384 numbered
keys in 1,024 groups of 16. Payloads cycle through 256 deterministic
values. The driver checks no run exists immediately before publication
and one exists after. It checks the slot and match counts and reopens
each project to compare every value. 4 KiB values trigger publication
on request 1,017 and 64-byte values on request 1,024. Order within each
size repeats AB BA BA AB in the first series and BA AB AB BA in the
second. Each series has 12 large and eight small pairs. All large-value trials precede the small ones.

The client and server share a 64 MiB cgroup with swap disabled and CPUs
2 and 3 on Atlas (Linux x86-64, ext4). CPU affinity does not reserve cores.
Pressure counters include startup, writes, restart and readback. RSS is the
server high-water mark before restart. Server CPU covers the write loop,
and the throughput timer includes two file checks outside request latency.
The trial does not isolate per-request disk service or model other tenants.
The control cannot detect code layout effects between release builds.

## Reproduce

Check the archived data in this directory with Python 3.10 or newer.

```sh
python3 -B review.py
```

For a fresh run from the repository root, use Linux with cgroup v2,
the pinned Docker images cached, registry access during the build,
CPUs 2 and 3 available and writable ext4 scratch. Only the scratch
export receives the patch. Keep the output for comparison.

```sh
set -eu
e="$PWD/benchmarks/results/2026-12-14-replay-control"
work=$(mktemp -d /var/tmp/emda-replay.XXXXXXXX)
echo "$work"
git archive 5961c6ea Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e/../2026-12-14-delta-publish/build.sh" "$e/"*.py "$e/"*.sh "$work/"
cd "$work"
gzip -dc "$e/probe.patch.gz" | git apply -
sh build.sh
bash driver.sh "$work"
sha256sum -c SHA256SUMS inputs.sha256
sh reverse.sh
sha256sum -c SHA256SUMS inputs.sha256
mkdir reverse
mv rows.jsonl.gz inputs.sha256 pressure.txt SHA256SUMS reverse/
cp "$e/replay.py" .
python3 -B review.py
```

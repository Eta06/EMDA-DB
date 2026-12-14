# Four concurrent TLS writers and cold file-cache recovery

The slot prototype reduced the maximum and p99.9 in all 16 pairs.
Across 51,200 requests per arm, 228 requests exceeded 50 ms with
foreground replay and five with the prototype. Both arms won eight
throughput comparisons. Keep the result scoped to long waits.

| Workload | Replay | Max ms | p99.9 ms | p99 ms | p50 ms | Keys/s | Server peak MiB | First read ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Insert | A foreground | 181.28 | 171.85 | 15.66 | 5.48 | 9,321 | 13.34 | 627.05 |
| Insert | C slots | 40.65 | 32.65 | 14.20 | 5.95 | 9,912 | 13.29 | 571.99 |
| Overwrite | A foreground | 165.80 | 152.80 | 17.06 | 6.22 | 9,260 | 10.98 | 467.41 |
| Overwrite | C slots | 48.59 | 33.03 | 18.44 | 6.54 | 9,227 | 11.00 | 464.80 |

Medians of eight process measurements. P99.9 is the fourth slowest
request in each trial. One foreground insert trial reached 541 ms.
The maximum reduction held in all other pairs too. The typical call
still matters. Median paired p50 rose 2.82% on inserts and 3.30% on
overwrites. Overwrite p99 rose 3.66% by median pair. No sustained rate
or memory saving is established.

All 32 restarts recovered 823,296 final values and 32 warmup keys.
Each trial reached the cgroup limit without OOM. All 48 worker
publications caught up before a forced foreground rollover. C left
median log tails of 16.00 and 17.64 MiB versus A's 9.57 MiB. First-read
time fell in six of eight pairs per workload with zero resident pages
across five fixture files before each restart. A real power cut,
physical device cache loss and independently witnessed recovery
remain separate qualification work.

## Failure checks and decision

Two [focused Linux tests](fill.log) ran against the same engine sources
with test-only additions after the timing campaign. The quota test
leaves 100 bytes, accepts a replacement and deletion after capture,
then rejects an oversized append and two publication attempts. It checks
that the prefix cache remains present, file usage stays within the quota,
no reservation remains and the old selection survives. Increasing the
quota allows publication and exact reopen.

A second test uses an exclusively owned 80 MiB Docker tmpfs with 256
inodes. It exhausts blocks and then inodes in separate trials after
late acknowledged changes. Both the filler and publication must fail
with kernel ENOSPC. Each trial requires the original selection, no new
run and zero outstanding reservation. After removing the filler the
test checks recovery, publication and a second reopen. This exercises
the private publication path. It does not emulate physical drive
failure, real ext4 exhaustion, or failure during a directory sync.

Keep the prototype out of the default path. The quota refusal happens
after the early replay has spent CPU. Before integration, address worker
budget admission, shutdown while replaying, scheduling under contention,
and fallback behavior when foreground writes outrun the worker. Repeat
with small quotas, repeated folds and independent writer processes.

## Design

A retains the 64 MiB foreground threshold. C uses the [56 MiB worker
and bounded slots](../2026-12-14-overlap-slots/) with the same synchronous
fallback. The unsigned release binary SHA-256
`86fa6ccc21f71a293ba3d34d52463e52a3040c60a12a0889c10364ab5b007011`
matches the previous experiment. Neither arm changes sync or ACK order.

Four Python threads use independent TLS sessions and disjoint keys.
Each sends 800 groups of 16 writes to one economy project after a common
start signal. Every fourth group goes to the same session. The 51,200
keys are either distinct or 200 passes over 256 keys with different
values on every pass. Only the final version of each key is checked.
Each of eight pairs uses fresh processes, in AC CA CA AC order twice.
Values are 4 KiB. The 1 GiB project quota is distinct from the shared
64 MiB, two-CPU cgroup on Atlas Linux. The driver shares a Python
interpreter. This excludes independent client processes, cross-writer
conflicts, single puts, network RTT and repeated folds.

CPU and server VmHWM are sampled after the write loop. The driver
requires a SIGKILL exit, changed selection and a single level-one run
after three publications. Before restarting it calls fdatasync and
POSIX_FADV_DONTNEED on each nonempty fixture data file, then checks
residency with mincore. The cache tuple counts files, resident pages
before eviction and pages after. Eviction time is excluded. The kernel
and host remain up and device and hypervisor caches may still be warm.
The extra sync after process loss precludes claims of power-loss safety.

First-read time includes process startup, a new TLS session and checking
the warmup key. Restart VmHWM is sampled then. The driver reads back all
final values through that session and requires clean exit. The reported
combined time adds the write and first-read intervals only. The samples
in each JSON row are concatenated in client order, not timestamp order.

## Reproduction

Use Bash on an isolated disk-backed x86-64 Linux host with CPUs 2 and 3,
the pinned Docker images cached and Cargo registry access for the build.
Run from the repository root.

```sh
set -eo pipefail
e="$PWD/benchmarks/results/2026-12-14-overlap-multi"
work=$(mktemp -d /var/tmp/emda-multi.XXXXXXXX)
git archive 6ad008b4 Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e"/{multi.py,multi.sh,review.py,fill.sh,fetch.sh} "$e/../2026-12-14-delta-publish/build.sh" "$work/"
cd "$work"
gzip -dc "$e/../2026-12-14-overlap-slots/probe.patch.gz" | git apply -
sh build.sh
timeout 640 sh multi.sh | gzip -n > wide.jsonl.gz
timeout 640 sh multi.sh overwrite | gzip -n > hot.jsonl.gz
python3 -B review.py
gzip -dc "$e/full.patch.gz" | git apply -
sha256sum -c "$e/inputs.sha256"
sh fetch.sh
sh fill.sh
```

For offline review run `shasum -a 256 -c SHA256SUMS` and
`python3 -B review.py` in this directory. Each line reports independent
medians for A and C, then the median within-pair percentage change and
the count of strictly lower C results.

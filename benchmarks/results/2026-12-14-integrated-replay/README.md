# Economy replay with four Linux writers

In the integrated build, enabling background replay cut requests over
50 ms from 243 to 32 per 51,200 requests (86.8%). The [prototype](../2026-12-14-overlap-multi/)
recorded 228 and five. Keep the feature opt-in. A one-second outlier,
longer log tails and a small increase in peak server memory warrant
more testing under sustained mixed load.

| Workload | Replay | >50 ms | Keys/s | p50 ms | p99 ms | p99.9 ms | Max ms | Peak MiB | Restart ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Insert | A off | 102 | 7,859 | 6.71 | 23.07 | 170.70 | 186.76 | 12.91 | 615 |
| Insert | C on | 11 | 8,914 | 6.54 | 22.55 | 38.29 | 59.72 | 13.08 | 562 |
| Overwrite | A off | 141 | 8,201 | 6.58 | 23.51 | 175.85 | 186.15 | 10.71 | 521 |
| Overwrite | C on | 21 | 8,764 | 6.63 | 21.98 | 37.68 | 52.42 | 10.79 | 498 |

Counts sum eight trials per row. Other columns are medians of eight
per-process measurements, including the maximum. Each latency sample
covers one acknowledged 16-key request. P99.9 is the fourth slowest
of 3,200 calls. Peak is server VmHWM sampled after writing. Restart
includes process startup, TLS and the first successful read.

Insert throughput rose in 8/8 pairs (median paired change +11.59%).
Overwrite throughput rose in 6/8 (+3.61%). Overwrite p50 increased
in 7/8 pairs (+0.92%). Insert p99 was split 4/8 (+0.14%). Median log
tails increased from 9.57 MiB to 18.08 MiB for inserts and 17.42 MiB
for overwrites. All 48 requested background publications completed.
Each trial produced one three-input merge. All 32 SIGKILL restarts
verified 823,296 final values in total plus 32 warmup keys. No cgroup
OOM was recorded. Every trial hit the cgroup memory limit.

**Outliers.** Worst individual insert requests were 240 ms off and
74 ms on. Worst overwrites were 938 ms off and 1,001 ms on. In C pair
1, 15 of the 21 slow overwrites in that arm cluster around requests
105–110 (zero based) in the four lanes. A pair 0 also had a cluster
early in the run. Both trials recorded over a second of cgroup I/O
pressure across the full lifecycle. The samples lack per-request
timestamps to attribute those stalls to any engine or host event.
All trials are included.

## Method

Unsigned optimized build of `0fda89ff5ba9b591d510b5298212410cde445a6c`
on Atlas Linux x86-64, SHA-256
`7f7dce1657157d8f165e30b76010f35a4041453d9aef6a62811a2f2050360e8d`.
Both arms enable the worker timeline. A sets `EMDA_PROBE_DELTA_REPLAY=0`
and C sets it to 1. The same server executable and Python SDK run
in one 64 MiB cgroup with swap disabled on CPUs 2 and 3. Project
quota is 1 GiB. The [driver](multi.py) follows the prototype workload.
Four threads use separate persistent hybrid TLS sessions and disjoint
keys. Each sends 800 groups of 16 values of 4 KiB each. Insert uses
51,200 distinct keys. Overwrite cycles through 256 keys 200 times.
Fresh processes run in AC CA CA AC order twice per workload.
The raw latency arrays concatenate lanes in client order.

After killing the process, the driver flushes and evicts the five
nonempty data files and checks zero resident pages with mincore.
It verifies the final version of each key after reopening. Kernel and
device caches can survive. Physical power loss, independent clients
on other hosts, interleaved readers, small quotas and repeated folds
require separate qualification. A large uncached prefix after folding
can send the following publication back to the foreground.

## Quota and filesystem exhaustion

[Both focused tests passed](fill.log) on Linux with the new test source
copied in after the timing run (test source SHA-256
`60ce64dfd888e638a9aee0963541fd55bff0a8c337bbcbefd9da6f5606b7f321`). The quota test reduces the limit after
capture, checks the next preflight refusal and retries after raising it.
The ignored test uses an isolated 80 MiB, 256-inode tmpfs. A late write
and deletion are acknowledged before the filler exhausts blocks or inodes.
Both fillers must hit kernel ENOSPC. The block case fails the free-space
check before staging. The inode case reaches file creation and receives
ENOSPC. Both preserve selection and release quota reservations. The test
then checks recovered values, retries publication and checks another
reopen. This targets the private replay method on tmpfs. The live worker
and real-device failures need separate tests.

## Reproduction

Run `shasum -a 256 -c SHA256SUMS` and `python3 -B review.py` here for
offline checks. To repeat on a disposable disk-backed Linux host with
the pinned images cached, use Bash from the repository root. The reviewer
checks the server and SDK digests in the archived results during review.
Compare any rebuilt binary's digest before interpreting a new run.

```sh
set -eo pipefail
e="$PWD/benchmarks/results/2026-12-14-integrated-replay"
prev="$e/../2026-12-14-overlap-multi"
work=$(mktemp -d /var/tmp/emda-replay.XXXXXXXX)
git archive 0fda89ff Cargo.lock Cargo.toml src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e"/{multi.py,review.py,fill.sh} "$prev"/{multi.sh,fetch.sh} "$e/../2026-12-14-delta-publish/build.sh" "$work/"
cp src/checkpoint_store/delta_quota/tests.rs "$work/tests.new"
cd "$work"
sh build.sh
timeout 640 sh multi.sh | gzip -n > wide.jsonl.gz
timeout 640 sh multi.sh overwrite | gzip -n > hot.jsonl.gz
python3 -B review.py
cp tests.new src/checkpoint_store/delta_quota/tests.rs
sh fetch.sh
sh fill.sh
```

# Deadline-only queue waits on Linux

A timed lock attempt that expires must compete again. A polls every 5 ms.
B lets a caller without a cancellation token wait for the remaining
deadline in one attempt. Both wake on unlock. Token polling, append,
sync, publication and acknowledgement order stay the same.

**Keep the current 5 ms policy.** In the 128 MiB four-process runs B
lowered median p99 in all four workload/replay combinations, with
or without the worker. In the 64 MiB threaded runs B reduced throughput
in all four combinations and raised p50 in all four. The two client
models also differ in available memory. Isolate them at the same limit
before selecting a policy. None of these runs measures point writes.

The 80 completed trials timed 256,000 batch requests. All 80 process
kills recovered 2,058,240 final key values plus 80 warmups in aggregate.
The 64 MiB process failure below is excluded from those counts.

| Series | Workload | Keys/s A → B | p50 ms | p99 ms | Gate p99 ms | Calls >25 ms | Calls >50 ms |
|---|---|---:|---:|---:|---:|---:|
| threads | insert | 11,356 → 10,401 | 4.93 → 5.10 | 10.46 → 10.96 | 6.53 → 6.89 | 48 → 91 | 48 → 78 |
| threads | overwrite | 11,609 → 10,679 | 4.87 → 5.23 | 9.11 → 9.40 | 5.12 → 6.42 | 48 → 48 | 48 → 48 |
| threads-on | insert | 12,629 → 11,785 | 4.71 → 5.10 | 10.86 → 10.71 | 8.25 → 7.43 | 71 → 44 | 30 → 4 |
| threads-on | overwrite | 12,390 → 10,290 | 4.88 → 5.68 | 10.99 → 12.04 | 8.51 → 8.54 | 13 → 11 | 0 → 0 |
| processes-off | insert | 9,334 → 9,597 | 6.28 → 6.22 | 15.75 → 11.54 | 12.47 → 7.95 | 71 → 48 | 51 → 48 |
| processes-off | overwrite | 9,538 → 10,920 | 6.17 → 5.47 | 15.78 → 10.31 | 11.64 → 7.13 | 59 → 48 | 48 → 48 |
| processes | insert | 8,962 → 9,614 | 6.66 → 6.57 | 20.27 → 12.26 | 16.93 → 8.78 | 239 → 44 | 17 → 0 |
| processes | overwrite | 8,980 → 9,159 | 6.66 → 6.93 | 19.88 → 13.94 | 15.14 → 9.84 | 93 → 7 | 9 → 0 |

The processes series has eight pairs per workload, worker on. The other
series have four pairs each. Threads uses the default worker policy.
Threads-on enables replay and processes-off disables it. Each column
compares A → B. In processes with replay, B lowered gate p99 in all
16 pairs and request p99 in 15. Long requests at synchronous rollover
persist even with a longer lock wait.

## Method and limits

The diagnostic uses one unsigned Linux x86-64 release executable from
`405f2a37` with [instrumentation](diag.patch.gz). Both policies pay for
the same instrumentation. B passes the remaining duration to the lock.
The [unmerged alternative](absolute.patch.gz) passes the absolute deadline instead, avoiding a
second relative clock conversion if the thread is descheduled. Repeat
with the uninstrumented candidate before making a release claim.

Each fresh server receives a warmup key, then four persistent hybrid
TLS sessions each submit 800 sequential atomic writes of 16 keys with
4 KiB values. Inserts use 51,200 different keys. Overwrites cycle over
256 keys partitioned by lane. The driver checks the selected merged run,
kills the server with SIGKILL, evicts file pages, confirms zero resident
pages and checks the warmup and every final value on restart. This
checks final state, not every intermediate overwrite or physical loss.

The first shared 64 MiB four-process attempt ended with a Docker OOM
event and exit 137 before a completed sample. No throughput is attributed
to that attempt. Separate processes, the parent driver and the server
then shared 128 MiB with background replay enabled. A separate 64 MiB
series used four Python threads and default foreground publication. Both
used CPUs 2 and 3 without swap. Compare A and B **within** a series.
Client topology, memory limit and replay policy differ between series.

Each A/B pair uses successive launches, in AB BA BA AB order per cycle.
Each trial reports nearest-rank request latency. Tables give medians
of trials except counts above 25 ms, which are totals. Gate times span
entry to write-lock acquisition through obtaining the state guard,
including scheduler delay. They exclude direct-write admission earlier
in the call. Raw gate pairs are wait and total through commit in µs.
They are in diagnostic output order, while call samples are grouped by
lane. Do not pair the two arrays by index. The stderr reader can affect
scheduling. The CPU sample includes server work until all lane results
reach the driver. Peak memory is server VmHWM only.

## Replay

From this directory run `shasum -a 256 -c SHA256SUMS` and
`python3 -B analyze.py */*.jsonl.gz` for offline checks. The analyzer pins
the recorded binary, SDK, arm order, memory limits, counts, eviction,
replay state and restart outcomes. It cannot independently reconstruct
the original value comparisons.

For new trials on a disposable Linux host, use Bash with Docker,
CPUs 2 and 3 and the same cached images. From the repository root:

```sh
set -eo pipefail
e="$PWD/benchmarks/results/2026-12-14-deadline-queue"
work=$(mktemp -d /var/tmp/emda-queue.XXXXXXXX)
git archive 405f2a37 Cargo.toml Cargo.lock src examples tests/fixtures scripts sdk/python deploy/harbor | tar xf - -C "$work"
cp "$e"/../2026-12-14-delta-publish/build.sh "$e"/{multi.sh,run.sh} "$work/"
cd "$work"
gzip -dc "$e/diag.patch.gz" | git apply -
sh build.sh
series() {
  cp "$e/../2026-12-14-integrated-replay/multi.py" multi.py
  gzip -dc "$e/$2.patch.gz" | git apply -
  mkdir "$1"
  MIB="$3" REPLAY="$4" CYCLES="$5" sh run.sh
  mv insert.jsonl.gz overwrite.jsonl.gz "$1/"
}
series processes multi 128 1 2
series threads threads 64 0 1
series threads-on threads 64 1 1
series processes-off multi 128 0 1
```

The initial OOM used the process driver with a hard-coded shared 64 MiB
cap. Avoid that setup. Verify any newly built digests before adapting
the analyzer for new results.

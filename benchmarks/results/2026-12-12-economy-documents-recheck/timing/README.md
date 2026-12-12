# Idle close around reclaim: timing re-check of `48b1cf2c` (2026-12-12)

**Result: PASS.** The 1.95 s timing that left `2453567b` open now closes about
2 s after the reclaim completes. No lost wake was seen in 46 sweep trials and
5 trials of the original script, and none was found by reading the code.

Source: `git archive 48b1cf2c` only (`source.sha256`). The server binary,
SHA-256 `c6cf5493…a895`, is identical to the one in `../report.json`. Linux 6.12
x86_64 VM, 8 CPUs, rustc 1.100.0 release build. Server: 64 MiB, no swap,
2 CPUs, 2 s idle timeout.

## Original `repro.py`, unchanged (`repro-report.json`)

| Reclaim started after the last request | Reclaim took | Closed after reclaim completed | Before (`2453567b`) |
|---|---:|---:|---|
| 0.3 s (2 trials) | 0.18–0.34 s | 2.05 s | 2.05 s |
| 1.95 s (3 trials, 2 on fresh servers) | 0.16–0.19 s | 2.05 s | still `open` after 15 s |

"Before" is from `../../2026-12-12-economy-documents-final`. This run did not
build the old binary.

SIGKILL and replay, same script: `records.log` 30,795,596 bytes with 3,222,733
bytes beyond the newest run. After restart: 0 mismatches in 24,002 records,
then 2 writes and 0 in 24,004. 8 simultaneous first requests: 1 `ok`, 7
`busy`, 0.18 s.

## Was the window really hit? (`sweep.py`, `sweep-report.json`)

A trial can pass by missing the window, so the sweep also records when the
server's `emda-idle` thread goes back to sleep
(`/proc/.../voluntary_ctxt_switches`, sampled every 2 ms, largest gap 5.7 ms)
on the same monotonic clock as the reclaim request.

| Delay | Trials | Reaper pass inside the reclaim | Closed after completion |
|---|---:|---|---:|
| 0.3 s (control) | 3 | none | 2.00–2.02 s |
| 1.95 s | 20 + 6 on fresh servers | all 26, at 1.99–2.00 s after the last request | 2.00–2.02 s |
| 1.85, 1.9, 1.93, 1.97, 1.99 s | 3 each | all 15 | 2.00–2.02 s |
| 2.05 s | 2 | see below | 2.01 s |

In the 41 trials from 1.85 to 1.99 s, a reaper pass found the project
`Transitioning` and the project still closed on time. At 2.05 s the project had
already closed; the reclaim request reopened it (the handler takes a lease
first), so the wake seen inside those requests is the reopen signal, not an
idle deadline. Those two are not window hits.

All 46 reclaims were accepted. Sweep writes: 76,595 acknowledged, none refused
or unknown. Final restart: 0 mismatches in 24,002 records.

Highest `memory.peak` of any server in both runs: 40.90 MiB (writer). No `oom`
or `oom_kill`, no maintenance errors.

## Why no lost wake remains (code reading)

`reap_idle` gives no deadline for a `Closed` or `Transitioning` project.
`Transitioning` ends in `Transition::finish` or its `Drop`. `finish` signals
the reaper whenever the result is `Open`; the other results are `Closed`, which
needs no deadline. A signal sent during a reaper scan stays pending until the
next `wait`. The one direct state restore in reclaim happens under the same
lock that took the state, so no scan can see it.

## A correction to the earlier description

The earlier README says the failure needs the idle deadline to fall inside a
reclaim. The reclaim request takes a lease first, which moves the real deadline
2 s further out. What landed in the window was the reaper's older, already
scheduled wake (about 2 s after the project opened). Any reaper pass during a
transition lost the deadline, including one scheduled for another project. The
fix covers this, since it re-arms on the way back to `Open`.

## Limits

- Reclaims took 0.14–0.34 s. Reclaims longer than the idle timeout were not run.
- Drain-timeout rollback was not exercised here, and no cargo tests were run.
- One project per server; the multi-project case rests on code reading.
- SIGKILL was sent with no write in flight and not during a reclaim. No
  power-loss test. Warm page cache.
- One VM that also runs other services. Client containers had no memory or CPU
  limit, as in the original script. The build was limited to 4 CPUs and 6 GiB.
- `run.sh` reads `repro.py` from the earlier evidence directory, which was
  untracked in git at the time of this run.

## Reproduce

```sh
sh benchmarks/results/2026-12-12-economy-documents-recheck/timing/run.sh <linux-docker-host>
```

No image was pulled or removed. Both lab directories and all containers made by
this run were removed (`cleanup.log`, checked again afterwards).

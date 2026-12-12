# Economy documents acceptance at `2453567b` (2026-12-12)

**Result: FAIL** (`report.json`): `idle close not observed`. The project still
reported `open` 30 s after its last request, with a 2 s idle timeout. Every
other check in the run passed. Restore tests passed.

## The failure: a reclaim can disable idle close

`reap_idle` returns `None` for a project that is not `Open`, including
`Transitioning` during a reclaim. The reclaim returns it to `Open` without
`IdleNotification::Reschedule` (`src/bin/emda_server/project.rs`). If the reaper's previously scheduled
wake falls inside a reclaim and no other project reschedules the reaper,
the reaper sleeps with no deadline. Later requests do not revive it.

`repro.py` reproduces it with the same server binary:

| Reclaim started after the last request | Reclaim took | Result |
|---|---:|---|
| 0.3 s (control, 2 trials) | 0.16–0.36 s | closed at 2.05 s |
| 1.95 s (3 trials, 2 of them on fresh servers) | 0.16–0.17 s | still `open` 15 s later, and 10 s after another request |

The reaper code did not change since `32346ac4`, so the earlier passing run
(`../2026-12-12-economy-documents-64m`) most likely missed the window. The
effect seen is that the project stays open; no data check failed. A later
commit, `4b37a997`, reschedules when a reclaim restores an open project. None
of the runs here include or test it.

See the [timed recheck on the corrected server](../2026-12-12-economy-documents-recheck/timing/).

## Acceptance run

```
python3.15 scripts/benchmarks/economy_documents_acceptance.py remote \
    --ssh <linux-docker-host> --rev 2453567b \
    --out benchmarks/results/2026-12-12-economy-documents-final
```

Linux 6.12 x86_64 VM, 8 CPUs, rustc 1.100.0 release build. Server: 64 MiB, no
swap, 2 CPUs. 12,000 documents and 12,000 KV keys, two rounds of replacement,
then deletes: 76,595 acknowledged writes, none refused or unknown, no client
errors. The five schema, duplicate and SQL refusals and the grant-1 reclaim
refusal behaved as expected.

- **Mismatches:** 0 in every exact check (24,002 to 24,006 records, including
  3,637 expected absences).
- **Writes:** 1,082–1,199/s from 4 clients, p99 5.8–7.6 ms, max 50 ms.
- **Grant-0 reclaim:** 31.66 MB to 9.01 MB in 0.37 s.
- **Busy on wake:** 7 of 8 simultaneous first requests got `busy` after each
  restart (about 25 ms). The idle wake got 8 `ok` only because the project
  never closed, so this run has no idle-wake sample.

| cgroup | Writer and reclaim | After graceful restart | After SIGKILL |
|---|---:|---:|---:|
| `memory.peak` | 45.98 MiB | 6.96 MiB | 7.70 MiB |
| Sampled anon peak | 5.79 MiB | 1.73 MiB | 1.79 MiB |
| `oom` / `oom_kill` / `max` events | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |

## Replay

The acceptance run reclaims before it restarts, so its restarts replay almost
nothing: only 2 writes follow the reclaim. `repro.py` therefore also sends
SIGKILL after the write phase with no reclaim first
(`supplement-replay-and-idle.json`):

- `records.log` 30,795,596 bytes; newest delta run boundary 27,573,134, so
  3,222,462 bytes of log lay beyond the newest run.
- After restart: 0 mismatches in 24,002 records, then 2 writes and 0 in 24,004.
- 8 simultaneous first requests finished in 0.17 s: 1 `ok`, 7 `busy`.
- `memory.peak`: 37.27 MiB writer; 24.42 MiB restarted server, which also ran
  three reclaims. No OOM.

No server counter reports replayed records, so the tail size is derived from
file sizes and the run file name.

## Restore CLI tests

`cargo test --locked --features server,packed-sql --bin emda-server
rebuild_economy` on a `git archive` of `2453567b` in `rust:1-bookworm`,
2 CPUs: **2 passed, 0 failed** (`restore-tests.log`).

The tests do not assert the log format. A second run added one assertion to
the scratch copy only, that the restored `records.log` is V3 (`EMDALOG3`); it
also passed (`restore-tests-v3-check.log`).

## Limits

- SIGKILL was sent with no write in flight. This is not a crash-during-write or
  power-loss test.
- The host page cache was warm, so restart times and peaks are not cold-cache
  values.
- One acceptance run, on a VM that also runs other services.
- `ECONOMY_STATS` counters do not cover the write window.

All three container images were already present; none was pulled or removed.
Lab directories and containers made for these runs were removed.

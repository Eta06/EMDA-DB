# Economy documents acceptance at 64 MiB (2026-12-12)

**Result: pass** (`report.json`). No mismatches, client errors, refused or
unknown workload writes, or OOM events.

## Reproduce

```
python3 scripts/benchmarks/economy_documents_acceptance.py remote \
    --ssh <linux-docker-host> --rev 32346ac4bbfc91508adf3e90899a600eb9ef5061 \
    --out benchmarks/results/<name>
```

Omit `--rev` to package the working source instead. The host needs Docker,
cgroup v2, OpenSSL and root. It builds in `rust:1-bookworm`, runs the server
in `debian:bookworm-slim`, and runs the SDK client in a separate
`python:3.15-slim-trixie` container. The client image is pulled, then removed,
when absent. Everything else lives in a new `/var/tmp` lab that is deleted
afterwards.

## Setup

- Linux 6.12 x86_64 VM, 8 CPUs; release build, rustc 1.100.0.
- Server container: 64 MiB, no swap, 2 CPUs, ephemeral loopback port, TLS
  certificate shaped as in `sdk/python/test_emda_db.py`.
- One project: `economy_documents: true`, 64 MiB data quota, 2 s idle
  timeout. `EMDA_PROBE_DELTA_TIMELINE=1` was set.
- 4 client workers on disjoint ids: 12,000 documents (with a schema) and
  12,000 KV keys, two rounds of replacing all of them, then deletes and some
  document id reuse. 76,595 acknowledged writes.
- Source: commit `32346ac4`; `project.rs` is `0b549129…`, identical to the
  then-uncommitted file the run was requested for. Per-file hashes are in
  `source.sha256`. Other edits in progress in the checkout are excluded.

## Phases

| Phase | Records checked exactly | Mismatches |
|---|---:|---:|
| After writes | 24,002 | 0 |
| After grant 0 reclaim | 24,002 | 0 |
| After idle close and concurrent wake | 24,002 | 0 |
| After graceful restart, plus 2 writes | 24,004 | 0 |
| After SIGKILL and restart, plus 2 writes | 24,006 | 0 |

The checks include 3,637 expected absences (deleted records and rejected
inserts). Missing, out-of-range and mistyped schema fields, duplicate insert
and SQL were refused with `invalid_operation`; reclaim with grant 1 was
refused with `limit`.

## Throughput and latency (4 sequential clients)

| Phase | Writes/s | p99 document / KV | Max |
|---|---:|---:|---:|
| Load | 1,187 | 7.9 / 7.9 ms | 56 ms |
| Churn 1 | 1,042 | 9.1 / 8.9 ms | 71 ms |
| Churn 2 | 1,182 | 6.3 / 7.1 ms | 48 ms |
| Deletes | 1,062 | 6.4 / 6.9 ms | 12 ms |

Exact reads ran at 6.2–6.8k/s with p99 of 1.2–1.7 ms.

## Memory and storage

| | Writing server | Restarted servers |
|---|---:|---:|
| `memory.peak` | 45.65 MiB | 6.8–7.2 MiB |
| Sampled anon peak | 5.71 MiB | 1.7–1.8 MiB |
| Sampled file peak | 38.84 MiB | 0 (see below) |
| `oom`, `oom_kill`, `max` events | 0 | 0 |

- 5 delta run files were observed and the worker did 1 merge and 0 folds.
- Reclaim with grant 0 folded 2 runs and took the store from 31.66 MB to
  9.01 MB in 0.56 s.

## Seen by users

- A wake with 8 simultaneous first requests returned `busy` to 7 of them in
  every case (about 25 ms to complete). Clients must retry `busy`. The smaller
  first run saw 3 to 6 of 8.

## Limits of this evidence

- Restarted containers show no file memory because the host page cache stays
  charged elsewhere. Their peaks are not cold-cache peaks.
- SIGKILL was sent while no write was in flight. This is not a crash-during-
  write or power-loss test.
- The `ECONOMY_STATS` lines do not cover the write window (their counters are
  zero for the writing server), so group-commit behaviour is not evidenced
  here.
- One run at this size, on a VM that also runs other services. No comparison
  with another engine.
- Economy stores publish a delta at 16,384 distinct tail keys, not at
  `data_log_bytes`. `report-1500-records-no-publish.json` is the first run
  (3,000 keys): every check passed, but it was marked failed because no delta
  publish was reached. It ran from a clean tree at the same commit with the
  harness before `--rev` was added.

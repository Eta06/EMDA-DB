# Automatic Harbor shutdown and concurrent wake on Linux

[Raw results](report.json) from AtlasServer. Server source `187d7a58`,
harness `af4dcc79`, release build with Rust 1.100.0 on Debian bookworm
and features `server,packed-sql`. The server SHA-256 is
`29242e044b890e6d2bc1796833bf7d0f4cd53c17b1c6597427ce8ae851355d6c`.
The subsequent index-only reclaim sizing and mixed transaction queuing
changes are outside this run.

On an isolated Linux test host, build the binary from the indicated snapshot.
Use a unique empty directory below a parent traversable by nobody. This drill
runs as root, installs a temporary systemd instance, reloads the manager and
mounts a disposable ext4 volume. Check that the unit, processes and mount
are gone before removing the scratch directory containing temporary keys.

```sh
python3.15 scripts/benchmarks/economy_harbor_acceptance.py \
  --binary "$BINARY" --sdk "$PWD/sdk/python" --deploy "$PWD/deploy/harbor" \
  --root "$EMPTY_FIXTURE" --auto-idle-seconds 5 --keys 20000 --clients 8
```

- Eight TLS clients passed through Harbor ingress, the systemd router and a
  single economy worker. Its cgroup had 64 MiB and no swap. Peak usage was
  10.84 MiB before shutdown and 3.67 MiB after wake. No OOM events.
- Growth and churn acknowledged 40,000 KV writes. Zero refusals, unknowns
  or mismatches. Throughput was 446 and 432 writes/s respectively on this
  shared host. Each operation used a new connection.
- Same-name SQL, document and KV checks used 16 keys, including scoped access
  checks and expected refusals. Reclaim folded two runs with zero grant in
  0.18 s. The resulting generation occupied 2,006,158 bytes.
- With a five-second idle setting, systemd reported inactive/dead after
  5.602 s. The previous process and cgroup were gone. All eight simultaneous
  status calls succeeded in 148–152 ms (rounded outwards). Exactly one new
  worker PID was observed during sampling and after wake. Its invocation
  ID differed from the old one. Full KV verification and the same-name
  checks passed after wake.

This exercises one project on one host. The router and ingress stay alive.
Only worker memory is counted. PID sampling cannot exclude a process shorter
than the observation interval. There was no host failure or power interruption.

## Opt-in client session follow-up

[Session run](sessions.json) at `d68ae7cc`, same host, quota, key count,
clients, idle interval and build options. Add `--sessions` to the command
above. Only the bulk client phases negotiated sequential sessions. Ingress
still connects to the worker on every request.

| Phase | New connection per request (ops/s) | Session (ops/s) | Session p99 (ms) |
| --- | ---: | ---: | ---: |
| Growth | 446 | 469 | 70.3 |
| Churn | 432 | 602 | 57.3 |
| Verification | 333 | 915 | 50.8 |

All 40,000 KV writes were acknowledged and verification found no mismatches.
The worker exited in 5.191 s. All eight concurrent wake requests succeeded
with one new process. Peak worker memory before idle was 12.00 MiB, with
no OOM. These are individual runs on a shared host and different builds.
Growth p99 increased from 62.1 ms. The figures do not establish a general
latency improvement.

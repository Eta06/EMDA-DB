# First TLS session after a worker restart

Atlas x86-64 ran the [unsigned c07758c6 Linux package](../2026-12-13-installed-upgrade/)
using the drivers in this revision. The [tables](table.md) show medians
in milliseconds, maximum observed process VmHWM in MiB and sent / received
TLS bytes. Medians are computed independently. The trials used two CPUs of
quota, 256 MiB including clients, no swap and isolated loopback networking.

## Findings

- With ML-DSA-65, time through the first economy GET via Harbor was
  61.96 ms after worker stop and 8.17 ms after storage close. With P-256
  the same figures were 56.65 and 7.15 ms. Both cases kept ingress running.
- Direct economy with ML-DSA-65 took 58.19 ms after process stop.
  The median launch to READY took 4.30 ms and session setup took
  52.74 ms. With P-256 those intervals were 3.41 and 52.35 ms.
- [Separate control](cold.json) with 16 ordinary processes, each serving
  three fresh SDK sessions, found 40–60 ms of server CPU during the first
  setup (combined user and system ticks, 10 ms resolution). Starting the
  client 100 ms after READY still cost over 50 ms at the median. Subsequent
  setup medians were below 4 ms. Each session authenticated and checked
  an absent key. These data localize a first-use cost without identifying
  a specific function. Delaying the connection alone did not eliminate it.
- [Management](gateway.json) mTLS list time rose from 2.47 to 4.61 ms.
  ML-DSA increased handshake traffic in both directions. Its response
  carried 15,883 TLS bytes compared with 2,395 for P-256. These samples
  exclude the initial key issue on each new gateway.

## Boundaries

[Stopped](restart.json) and [closed](routes.json) trials each ran 16 SDK
sessions on each of two independently issued chains per profile, route
and algorithm, in P-256 / ML-DSA-65 / ML-DSA-65 / P-256 order. All
1,024 GETs matched a random 64-byte value seeded directly on the worker.
The economy project used a 16 MiB data allowance. All connections used
hybrid TLS 1.3 with X25519MLKEM768 and TLS_AES_256_GCM_SHA384. Changing
the signatures did not change the negotiated key exchange.

- Stopped trials started a fresh worker for each session and required
  clean termination after it. The worker opens storage eagerly.
  Direct total begins before process launch and client construction.
  Harbor total begins before client session setup. The first upstream
  relay starts the worker inside the first GET, including the start
  interval in the reported GET time. Do not add that interval again.
- Closed trials first observed the running worker's storage close,
  then checked that it reopened. Total starts before session setup.
  Each Harbor GET creates a new upstream connection. The ingress and
  worker use separate roots. Listener byte counts come from separate
  handshake probes to client completion. Upstream counts include
  whole exchanges with the GET and response. Neither includes IP headers.
- Gateway measurements interleave four live processes and verify 64
  authenticated lists plus wrong-token refusals. Total includes TCP.
  The request interval includes server verification of the client.
- Peak process RSS readings are approximate and do not establish a
  simultaneous memory peak. These small trials omit systemd startup,
  provider fencing, WAN latency, large databases, cold disk, concurrent
  load and production issuers. The relay is a benchmark fixture.
  See [systemd wake coverage](../2026-12-13-harbor-idle-grants/).

An initial run stopped at gateway fixture construction after changes to
the test chain type. The measurement now uses the common identity fields.
All timed suites were rerun from scratch. The [47 Linux packaged TLS
checks](linux.log) passed separately with 512 MiB, including the new
management and worker restart tests. This is development evidence.
Candidate replay and independent review are still required.

## Replay

On a Linux Docker host with the pinned Python image cached, export
`scripts sdk/python deploy/harbor` from this revision into a disposable
directory. Add `run.sh`, `cold.py` and the retained archive as
`candidate.tar.gz`. Run `sh run.sh` there. Archive and server hashes are
required before measurement. For the archived results run from the repo root

```sh
r=benchmarks/results/2026-12-13-installed-wake
sha256sum -c "$r/sources"
(cd "$r" && sha256sum -c SHA256SUMS && python3 -B summary.py | diff -u table.md -)
```

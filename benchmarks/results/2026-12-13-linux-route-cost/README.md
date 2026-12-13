# Linux cost of three-level TLS identities

This run used the **unsigned development package** from `b8d2927c`.
It still reports version 0.9.0. [Build metadata](BUILD-INFO.json) and
[package checks](build.log) distinguish this binary from the published
0.9.0 release. Atlas ran each Python driver in a disposable container
on a shared x86-64 VM with two CPUs of quota, 256 MiB including clients
and servers, no swap and only loopback networking.

## Verified reads after storage close

Each row covers 32 fresh SDK sessions, 16 each on two server processes.
For each profile and route the process order was P-256, ML-DSA-65,
ML-DSA-65, P-256. Each process had fresh private root, intermediate and
leaf keys. Ingress and worker used different roots. Sessions required
TLS 1.3, X25519MLKEM768 and TLS_AES_256_GCM_SHA384. A direct control
connection wrote a random 64-byte marker, then polled for closed storage
before each sample. Each session read the marker twice. The control
connection then confirmed storage was open. All 512 reads matched.

Medians in milliseconds, rounded independently. Setup includes creating
the Python client session. First GET includes reopening storage. Total
runs from start of setup to first read completion. Each Harbor GET uses
a fresh upstream connection, even on the second read. The final columns
are the largest Linux process VmHWM readings in MiB before shutdown.
These are approximate process RSS peaks and must not be added together
as a simultaneous peak.

| Profile | Route | Identity | Setup | First GET | Total | Second GET | Worker | Ingress |
|---|---|---|---:|---:|---:|---:|---:|---:|
| Ordinary | Direct | P-256 | 3.10 | 0.90 | 4.22 | 0.17 | 8.65 | — |
| Ordinary | Direct | ML-DSA-65 | 4.00 | 0.74 | 4.79 | 0.20 | 8.75 | — |
| Ordinary | Harbor | P-256 | 2.91 | 3.23 | 6.21 | 1.85 | 8.73 | 6.80 |
| Ordinary | Harbor | ML-DSA-65 | 3.72 | 3.26 | 7.02 | 2.20 | 8.72 | 6.86 |
| Economy | Direct | P-256 | 2.83 | 1.10 | 4.02 | 0.18 | 9.51 | — |
| Economy | Direct | ML-DSA-65 | 3.75 | 1.26 | 5.14 | 0.20 | 9.48 | — |
| Economy | Harbor | P-256 | 2.98 | 3.55 | 6.54 | 1.89 | 9.59 | 6.85 |
| Economy | Harbor | ML-DSA-65 | 3.82 | 4.00 | 7.90 | 2.16 | 9.45 | 6.70 |

[Route samples](routes.json) include separate Python memory BIO probes
over real sockets to each listener. Up to client handshake completion
they sent 1,518 TLS bytes and received about 2,355–2,360 bytes with P-256
or 15,843–15,847 with ML-DSA-65. The fixed relay counted **whole**
ingress-to-worker exchanges including the framed GET, response and TLS
traffic. The medians were 1,700 bytes upstream and 2,538–2,539 back
with P-256 or 16,026 back with ML-DSA-65. TCP/IP headers are excluded.

An [initial diagnostic](nagle.json) omitted the deployed relay's
`TCP_NODELAY` on its TCP socket. Median second GETs with ML-DSA-65 took
over 43 ms through that relay. The table uses a rerun with the socket
option already present in [Route.connect](../../../deploy/harbor/route.py).
The initial diagnostic is excluded from the reported medians. The deployed
route code did not change.

## Management gateway

[Gateway samples](gateway.json) cover 64 authenticated list operations,
32 per identity, alternating four live gateways in the same ABBA order.
Each issued a key and rejected a bad token before measurement. Every
sample required a fresh handshake, the expected server chain, both
expected signatures and the exact list result. First connections are
separate. Handshake timing ends at the client, so the request interval
includes the gateway's client identity verification. Total includes TCP.

| Identity | Client → server bytes | Server → client bytes | Handshake ms | Request ms | Total ms | Max VmHWM MiB |
|---|---:|---:|---:|---:|---:|---:|
| P-256 | 2,548 | 2,396 | 2.01 | 0.72 | 2.80 | 6.89 |
| ML-DSA-65 | 16,035 | 15,883 | 4.44 | 0.84 | 5.43 | 6.57 |

The [39 checks](checks.log), [listener and worker rotation](chain.log)
and [management rotation](management.log) passed on this executable.
Scope excludes a stopped worker process, systemd startup, production
issuers, WAN traffic, concurrent loads and the final signed candidate.
The sample count does not establish a tail latency or memory advantage.

## Replay

Use a fresh Linux directory, the two pinned images, Docker and Python 3.
Export `Cargo.toml Cargo.lock LICENSE NOTICE docs/LINUX_RELEASE.md src
examples tests/fixtures sdk/python sdk/node deploy/harbor scripts` from
`b8d2927c` with git archive. Place [source](source), [build.sh](build.sh)
and [routes.sh](routes.sh) alongside Cargo.toml and run `sh build.sh`.
For the tests overlay the scripts from this evidence commit, including
the OpenSSL 3.0 fixture fix from `2cc496f3`. Run `sh routes.sh`. The build
downloads locked dependencies. The relay uses a fixed route without
systemd. No Apple or external CA services are needed.

For the saved evidence run `sha256sum -c route-digests` and
`python3 summary.py` here. The summary pins the development binary digest.
It prints microseconds, MiB and bytes in the table order.

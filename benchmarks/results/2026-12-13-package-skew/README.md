# Linux package upgrade and Harbor isolation rehearsal

Atlas x86-64 ran the published 0.8.0 and 0.9.0 Linux archives against
the [unsigned development package](../2026-12-13-linux-route-cost/BUILD-INFO.json)
from `b8d2927c`. Both the development binary and the newer baseline print
0.9.0. The development server SHA-256 is
`f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a`.
The drivers and client builds used `6d7a5e68`, with unchanged src, Cargo
manifest, lockfile and SDK trees since the package build. See [pins](pins),
[unpack checks](unpack.log) and [client digests](client-build.log).

## Observations

- [0.8](matrix-0.8.0.log) and [0.9](matrix-0.9.0.log) passed all 24
  worker, route and profile combinations together. Released and current
  SDK calls worked. Python, Node and Rust batch reads succeeded on the
  development worker directly and via its own ingress. Every path with
  an older worker or ingress rejected batches. Old readers reopened
  upgraded stores and read after reclaim. Restoring the preserved
  pre-upgrade generation also passed for each baseline.
- [0.8 recovery](recovery-0.8.0.log) and [0.9 recovery](recovery-0.9.0.log)
  passed on ordinary and economy. Each profile saw three process kills.
  The first two final requests had unknown outcomes. Their recovered
  states remained stable. An independent read saw revision 3 before
  the last kill and recovery returned revision 3. Preserved generations
  stayed unchanged. Each older server created encrypted archives that
  the development server restored on the same host. All six negative
  checks per version refused bad keys or damaged archives.
- [SDK and transfer log](sdks.log) records 47 Python tests, 25 Node
  tests, two SQL scope tests and eight Harbor tenants. The separate
  [pressure run](pressure.json) verified 194 acknowledged writes and
  142 busy refusals. All refusals came from the overloaded tenant in
  each round. Both stalled readers recovered. Neither run recorded OOM.

Runtime containers had two CPUs of quota, 512 MiB including clients and
servers, no extra swap and loopback only. The SDK container peak includes
earlier tests. Harbor used a modeled ownership provider with real processes.
This run leaves clean-host installation, signed candidate identity,
cross-host fencing, hardware power loss and final RC replay open.

## Replay

From this directory run `sha256sum -c *.sha` and `python3 check.py` to
check the six captured outputs. The checker targets this run's log format.
Checksums alone do not establish provenance.

For a fresh run, export Cargo.toml, Cargo.lock, src, examples, tests,
sdk/python, sdk/node, scripts and deploy/harbor from `6d7a5e68` with
git archive to a private, empty Linux lab. Copy the shell scripts and
pins here into that lab. Run export.sh in a disposable Git checkout with
both release tags and copy sdk.pack to the lab. Supply each GitHub release
asset emda-db-VERSION-x86_64-unknown-linux-gnu.tar.gz as VERSION.tar.gz,
the retained development package as candidate.tar.gz and the Linux Node
24.19.0 executable from nodejs-wheel as node. Verify pins before extraction.
With the pinned Docker images cached, run from the lab root

```sh
set -eu
sh unpack.sh
sh build.sh
sh run.sh recovery
sh run.sh matrix
sh sdks.sh
sh pressure.sh
```

The client build needs Cargo dependency access. The runtime commands
print fresh digests. Timings, archive ciphertext, PIDs and refusal counts
can vary. Keep new outputs separate from this record.

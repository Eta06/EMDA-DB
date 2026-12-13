# Harbor authorization across worker transfers

On Atlas Linux x86-64, all four runs passed. Each used four ordinary and
four economy projects with one TLS ingress. Each project had five worker
starts. The same restricted SDK session stayed open through the first four
starts. The last check used a new session after idle shutdown and wake.

| Run | Scope checks | Peak MiB | Burst ACK / busy / verified | OOM kills |
|---|---:|---:|---:|---:|
| [Standard](standard.json) | 40 | 44.69 | — | 0 |
| [Pressure](pressure.json) | 40 | 44.50 | 194 / 142 / 336 | 0 |
| [Standard repeat](repeat/standard.json) | 40 | 44.74 | — | 0 |
| [Pressure repeat](repeat/pressure.json) | 40 | 44.52 | 195 / 141 / 336 | 0 |

Before any worker started, each project rejected a neighboring token and
denied a mixed KV batch, a private document and an out-of-scope SQL query.
Each worker held two SQL rows. The reader had to see exactly its own tag
without an explicit WHERE clause. An operator checked both rows, private
documents and raw KV markers after the read-only user tried conditional KV,
document and SQL edits. The drill required explicit forbidden responses.

The ingress grant for handoff/ stayed constant. Alpha allowed the marker.
During a lost claim reply the scoped batch returned unavailable. Beta
alone dropped the grant and refused the entire batch. Returning to alpha
restored access. The check repeated after SIGKILL and recovery, and then
after idle wake. A [negative control](check.sh) deliberately retained the
grant in a two-project throwaway fixture. The [specific assertion](control.log)
failed as expected and no success report was emitted.

The first attempt with 16 ingress connections ended in TLS EOF on an
operator connection. The final fixture reserves capacity for eight extra
long-lived sessions by setting the ingress limit to 24. The cause of the
EOF was not independently traced. The product defaults did not change.
Pressure runs kept the single in-flight request per project, forced noisy
and stalled clients, and checked that each refused burst write was absent.
All processes shared two CPUs and 512 MiB including file cache with no
extra swap. Seed times include new fixture writes and are not comparable
to older runs. These local process moves use shared storage and a simulated
provider. Physical fencing, host failure and power loss remain untested here.

## Reproduction

Use a disposable Linux checkout of 9f01ad7c with the two pinned Docker
images cached. The server was compiled from c320b226 with identical Rust
sources. The SDK matrix helper SHA-256 was
`650c3285a2b73a55668d50c0952cc5d408f842f257ca5604b3ba85454950dbbf`.
[Run log](run.log) and [repeat log](repeat/repeat.log) pin the drill,
server and reports. The negative control creates scripts/stale.py in the
disposable copy. Run these commands from its repository root.

```sh
set -eu
p=benchmarks/results/2026-12-13-harbor-transfer-scope
docker run --rm --pull=never --cpus=2 --memory=2500m --memory-swap=2500m \
  -v "$PWD:/work" -w /work -e CARGO_INCREMENTAL=0 \
  rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94 \
  cargo build --locked --release --features server,packed-sql --bin emda-server -j2
sh "$p/run.sh"
sh "$p/check.sh"
```

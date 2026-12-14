# Harbor worker permissions during ownership transfer

A restricted reader kept its ingress session across the move to beta,
return to alpha and worker process loss. Ingress allowed the handoff
KV prefix, collection and SQL table throughout. Beta alone removed all
three grants. Each beta read had to return exactly `forbidden`. An admin
checked each marker's contents at every generation. The same reader
still saw the permitted items row and never saw the hidden control row.
A fresh reader repeated the check after idle wake.

All four completed runs checked five generations per project across
four ordinary and four economy projects. That gives 160 scope checks
including 32 beta checks, each with three explicit handoff read refusals.
All nine drill tests also passed inside the container.

| Run | Burst attempts | Busy | Acknowledged | Verified | Container peak bytes |
|---|---:|---:|---:|---:|---:|
| release.json | — | — | — | — | 45,281,280 |
| both4.json | 336 | 141 | 195 | 336 | 50,130,944 |
| both5.json | 336 | 139 | 197 | 336 | 50,470,912 |
| both6.json | 336 | 135 | 201 | 336 | 51,015,680 |

Only the noisy tenant saw busy during bursts. Every refused key was
absent. Both stalls per combined run preserved neighbor progress.
No OOM events. The container includes the harness and workers.

## Limitations and incomplete attempts

[Failure excerpts](attempts.txt) cover four interrupted overload runs
with a one-slot ingress throughout. Each received busy before reaching
the burst phase. A previous reply can still own the slot during TLS
flush. The exact timing was not traced. Three initial split-ingress
runs failed because the second ingress used the wrong key path.
Passing runs explicitly supply the shared test key path. They use the
default route capacity for ownership checks and a separate one-slot
ingress for overload and stalled replies, against the same routers and
workers. They do not qualify ownership changes under a one-slot limit.
No refusal was reclassified as success. The fixture uses local ownership
and shared storage. Remote fencing and cross-host partitions remain open.

## Replay

Linux arm64 guest, rustc 1.100.0, Python 3.15.3. The unsigned server
was built at 1653320b with `cargo build --offline --locked --release
--features server,packed-sql --bin emda-server`. Use the drill from
this change with SHA-256
`36fa20d41bfe9f78af3bd359782c18d6dc0b3887b7d5aaf08b7c5ca56cca1542`.
Run from a disposable source export with no secrets.

```sh
set -eu
run_drill() {
  docker run --rm --network=none --cpus=2 --memory=512m --memory-swap=512m \
    -e MALLOC_ARENA_MAX=2 -v "$PWD:/repo:ro" -w /repo \
    python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
    python -B scripts/harbor_transfer_drill.py target/release/emda-server --tenants 8 "$@"
}
for n in 4 5 6; do run_drill --overload --stalled-replies >"both$n.json"; done
run_drill >release.json
```

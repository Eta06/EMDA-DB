# Harbor scoped writes after transfer, crash and idle stop

Eight projects per run, four ordinary and four economy. Across three runs
all 192 denied operations returned `forbidden` without an observed provider
call, audit event or worker start. After wake, each project returned its
own 64 new 1 KiB values. All 1,536 matched. All denied batches left their
old value and 63 absent keys intact.

Each project moved from alpha to beta and back, recovered from a worker
SIGKILL and stopped after the idle threshold. The harness explicitly called
the router's idle check. One scoped write-only session then attempted a
64-key write with the last key outside its grant, a grouped read, document
and SQL reads, status, usage, wake and reclaim. The standard release drill
now checks these operations and synchronizes all eight authorized worker
starts at a barrier inside the local provider. Every project started one
worker for this wake, retaining the final owner and epoch.

| Trial | Ordinary median ms | Economy median ms | Container peak MiB |
|---|---:|---:|---:|
| [Cold](cold.json) | 336.46 | 319.71 | 45.07 |
| [Cold repeat](repeat.json) | 315.98 | 216.79 | 45.39 |
| [Warm after overload](overload.json) | 25.80 | 20.96 | 46.27 |

Each median uses four one-shot 64-key requests, timed from SDK call to
acknowledgement, including connection setup and any barrier wait.
In the overload trial competing writes drove the cold starts first.
Of 336 separate burst writes, 192 were acknowledged and 144 returned
`busy` on the overloaded routes. Readback checked all 336 outcomes.
There were no cgroup OOM events. Peaks include the clients, routers,
workers, ingress and file cache. These small synchronized samples do
not establish typical latency or a performance ranking.

## Reproduction

Use the [unsigned package rehearsal](../2026-12-14-dependencies/)
with archive SHA-256
`4ab839db6067dfb21e04374cd3d2c44431965938f66fc8d5d70202b3ac63fc43`.
On Atlas Linux x86-64 we exported scripts, sdk/python and deploy/harbor
at `bc793d44` with the [updated drill](../../../scripts/harbor_transfer_drill.py)
from this revision. Verify SHA256SUMS and unpack at the export root.
Use a disposable container with the pinned Python image locally available.

```sh
set -e
for run in cold overload repeat; do
    extra=''
    if [ "$run" = overload ]; then extra=--overload; fi
    docker run --rm --network=none --cpus=2 --memory=512m --memory-swap=512m \
        -e MALLOC_ARENA_MAX=2 -v "$PWD:/repo:ro" -w /repo \
        python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
        python -B scripts/harbor_transfer_drill.py \
        /repo/emda-db-0.9.0-x86_64-unknown-linux-gnu/bin/emda-server \
        --tenants 8 $extra > "$run.json"
done
```

Expected routing refusals occur during injected claim loss and worker
failure. Require zero exit status for each invocation. The provider runs
inside the harness with shared storage on loopback. Physical fencing,
systemd idle scheduling and signed-candidate qualification remain open.

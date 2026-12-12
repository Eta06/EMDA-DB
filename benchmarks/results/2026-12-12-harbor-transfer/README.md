# Harbor worker transfer under faults

Atlas Linux x86_64, two CPUs, no swap. Each independent run used eight
projects split evenly between ordinary and economy with SQL and documents.
One TLS ingress routed requests over Unix sockets to eight independent
project routes. Each route could start a real server on either of two
distinct loopback addresses. The clients, controller, ingress and all
workers shared one cgroup. The measured peak includes file cache.

| Executable | Container limit | Peak MiB | Worker starts | OOM kills |
|---|---:|---:|---:|---:|
| [Debug](debug-128.json) | 128 MiB | 86.60 | 40 | 0 |
| [Debug, release workflow mounts](debug-512.json) | 512 MiB | 86.71 | 40 | 0 |
| [Unpacked optimized server](packaged.json) | 512 MiB | 42.12 | 40 | 0 |

Each project rejected its neighbor's token before any worker started.
The client then wrote and read KV, document and SQL values with the same
name. The controller stopped alpha and recorded a transfer intent. The
local provider accepted beta's claim but withheld its reply. A new
controller object read the pending intent from disk. Reversing direction
failed. An attempted write through ingress returned unavailable. Retrying
the move twice with the same destination confirmed the same epoch and
started only one beta. All three initial values were intact.

After new writes on beta, an authenticated TLS session on the router
held the return move in drain. Its final conditional write was acknowledged
before disconnect. Alpha at epoch 3 saw that value and all three revised
values. The driver killed alpha without a write in flight. A read returned
unavailable, then a fresh connection woke the same owner and verified the
data. The driver called the router's idle check after the idle interval,
confirmed process exit and woke every tenant again. All checks passed.
The JSON records five process starts per project, ownership decisions and
the initial seed duration including writes and reads.

## Reproduction and boundaries

Server sources at 1371cd24, unchanged in 9f34c19c, with the drill and
packaging instructions at 9f34c19c. Build with Rust 1.100.0 on Debian
bookworm using `cargo build --release --locked --features server,packed-sql
--bin emda-server`. The disposable archive followed the Linux release
workflow with the checkout version 0.7.0 and commit 9f34c19c. It was
never published. The archive SHA-256 was
`3c810541272e5431a7c223eb28a65091b68157be762f6b1f4a38906d89c5d727`.
The extracted server matched the build output and both checksum lists
passed. Use an absolute path to the extracted binary as EMDA_SERVER.

```sh
docker run --rm --network=none --cpus=2 --memory=512m --memory-swap=512m \
  -e MALLOC_ARENA_MAX=2 -v "$EMDA_SERVER:/server:ro" \
  -v "$PWD/scripts:/repo/scripts:ro" -v "$PWD/sdk/python:/repo/sdk/python:ro" \
  -v "$PWD/deploy/harbor:/repo/deploy/harbor:ro" -w /repo \
  python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d \
  python -B scripts/harbor_transfer_drill.py /server --tenants 8
```

[Harness](../../../scripts/harbor_transfer_drill.py) uses a local provider
that refuses overlapping worker generations, a shared directory per
project and an authenticated storage-open probe. It bypasses the production
volume-size check. The control sockets, fleet state files, router, TLS,
ingress, server and SDK are real. No physical device changed hosts.
There was no systemd supervisor, controller process kill, partition,
quorum loss, volume-fencing test or power cut. Tiny fixtures and different
build modes preclude sizing a deployment from these peaks.

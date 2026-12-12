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

## Stalled TLS responses

Repeat the Linux command above with `--tenants 8 --stalled-replies`.
This test uses the local provider. It gives each project one ingress slot.
After the transfers, crashes and idle wakes, an ordinary project and an
economy project each serve a 96 KiB value to a deliberately slow reader.
The reader submits 64 GET frames with a small receive buffer, then stops
reading. The test samples the ingress TCP transmit queue until it stays
stable for 80 ms while the router has no active worker connection.
A second GET on that project must return busy. The neighbor must still
return the expected bytes. Aborting the slow connection must release the
slot and leave the value intact. Only explicit busy responses during the
final read-only recovery check allow a retry.

The control used ingress sources from `518d280d` with the same inline
scan edits as the candidate. It failed on the first stalled response
with `project slot released during stalled TLS reply`. Its executable
SHA-256 was `9576a5e84628baf162c6e0fcd7d14a6fee9651d6a9182eb98a68d7319c7c2385`.
The fixed ingress retains the admission permit through the downstream flush.
All six stalls recorded 1,792,000 queued bytes, a busy response, a
successful neighbor read and successful recovery. No OOM events occurred.

| Atlas run | Whole group peak MiB |
|---|---:|
| [One](stall1.json) | 86.85 |
| [Two](stall2.json) | 87.04 |
| [Three](stall3.json) | 86.80 |

These are debug builds with `CARGO_PROFILE_DEV_DEBUG=0`, incremental
compilation off and `server,packed-sql`. The 512 MiB limit covers the
driver, ingress and workers together. The queued byte count depends on
the host TCP buffers. This test uses a dedicated Linux network namespace
and requires a visible /proc/net/tcp. It does not establish an upper
bound for the memory consumed by unauthenticated connections.

## Correlated wakes under overload

The [Linux run on 742e2516](overload.json) and an [earlier trial on
7a72b4a6](overload-initial.json) used the drill at 0290df44, with 128 MiB
and no swap for the entire process group. Use the Docker command above
with `--memory=128m --memory-swap=128m` and append
`--overload --stalled-replies`. The executable was built with the same
release features as above. These two runs used the binary directly.

After the ownership and process-loss checks, all eight workers went
idle. The drill held starts until all eight providers had a wake request.
One tenant received seven simultaneous conditional creates, and each
other tenant received one. The drill synchronized 12 rounds of these
14 clients, then repeated them with a different overloaded tenant and
the workers already open. Ingress allowed one in-flight request per tenant.
The timings below include TLS connection setup and explicit refusals.

| Build | Series | ACK | Busy | Slowest request in first burst (ms) |
|---|---|---:|---:|---:|
| 7a72b4a6 | Cold | 97 | 71 | 306.09 |
| 7a72b4a6 | Warm | 96 | 72 | 63.66 |
| 742e2516 | Cold | 96 | 72 | 343.14 |
| 742e2516 | Warm | 96 | 72 | 62.70 |

Each run checked all 336 keys including absence after refusal. Only the
overloaded tenant got busy. Each tenant completed at least one write in
every round. Neither run retried a write. Every project started exactly
one worker on the correlated wake and five across the complete drill.
In both runs two stalled downstream replies held the tenant slot and
neighbor reads still worked. Peaks were 43.13 and 43.07 MiB respectively
with no OOM events. This tests the local provider on one Linux host.
There was no cross-machine partition or host fencing test.

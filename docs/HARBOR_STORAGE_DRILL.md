# Disposable Harbor storage qualification drill

[`scripts/tests/harbor_storage_drill.py`](../scripts/tests/harbor_storage_drill.py)
runs a real QEMU NBD export, a temporary raw-backed image and Linux kernel NBD
clients behind Harbor's actual term provider. It is a small, reproducible
block-layer qualification fixture for a disposable Ubuntu VM or CI runner. It
replaces simulated storage callbacks with block writes, flushes, reads and
connection failures while leaving Harbor, Ceph and cloud deployments unchanged.

## Relationship to the production fencing paths

The drill deliberately reuses
[`deploy/harbor/term_provider.py`](../deploy/harbor/term_provider.py). For both
the initial claim and the move, that provider serializes the operation under
its project lock, persists the highest controller term, invokes the configured
retirement executable before a replacement claim and validates the backend's
owner, epoch and active state. The drill also confirms that a lower controller
term cannot act after either claim.

The local backend in the drill implements the provider's `inspect`, `claim`,
`ensure` and `sleep` contract. Its `retire` command records and kills only the
QEMU process created for the current owner, removes that owner's Unix socket
and persists the inactive state before the claim can advance.

Production Ceph deployments should continue to use
[`deploy/harbor/ceph_nbd_fence.py`](../deploy/harbor/ceph_nbd_fence.py) and
[`deploy/systemd/emda-rbd-gateway@.service`](../deploy/systemd/emda-rbd-gateway@.service).
That path additionally checks the Ceph cluster and image identity, requires a
single RBD watcher, verifies the systemd stop policy, removes the gateway
socket and blocklists the recorded Ceph session. Its optional independent host
fencer gates session retirement on confirmed gateway power-off. EBS lifecycle
and Redfish host fencing remain separate deployment-specific paths.

The raw-file fixture cannot supply those Ceph or power proofs. It exercises the
shared term-provider contract and real NBD revocation, providing a portable
precursor to the multi-host Ceph qualification described in
[`SCALE_TO_ZERO.md`](SCALE_TO_ZERO.md).

## Prerequisites

- A dedicated, disposable 64-bit Ubuntu 24.04 VM or an equivalent CI runner.
  Run the privileged step as root. A hosted CI runner must permit `modprobe`;
  otherwise use a disposable self-hosted VM.
- Python 3 and the Ubuntu packages `qemu-utils`, `nbd-client`, `util-linux`
  and `kmod`.
- A kernel with the `nbd` module and two completely unused `/dev/nbdN`
  devices. The runner loads `nbd` with `nbds_max=8 max_part=0` only when the
  module is not already loaded.
- At least 16 MiB of free capacity in the selected work filesystem, plus a
  small margin for metadata and logs. `--work-directory` selects that
  filesystem and defaults to `/var/tmp`; choose a directory on the disk whose
  I/O path is being qualified.
- No production workload, mounted NBD device, cloud credential, Ceph cluster,
  external network endpoint or physical management device is needed.

The runner accepts only block devices named `/dev/nbdN` with NBD major number
43. Before use it requires a zero configured size, no client PID, holders or
mounts, and a successful exclusive-open check. It never partitions or formats
a device and never writes to an existing filesystem or physical disk.

## Run in CI

From the repository root:

```sh
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  python3 qemu-utils nbd-client util-linux kmod

# Portable state-machine and safety tests; no root or NBD module required.
PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest -v scripts.tests.test_harbor_storage_drill

# Real storage qualification in the disposable Linux VM.
sudo python3 scripts/tests/harbor_storage_drill.py run \
  --work-directory /var/tmp
```

For a manually managed VM, two known-unused devices can be selected explicitly:

```sh
sudo python3 scripts/tests/harbor_storage_drill.py run \
  --device /dev/nbd0 --device /dev/nbd1 --work-directory /var/tmp
```

The default image is 16 MiB. `--image-mib` accepts 16 through 64. A successful
run prints one JSON document with the selected devices and a `checks` object.
All checks are assertions; a failed assertion, command, timeout or cleanup
returns a nonzero status.

## Qualification sequence

1. Claim epoch 1 for `alpha` at controller term 100 and start a QEMU NBD export
   of a new sparse raw image. Connect the first kernel NBD device, write a
   unique 4 KiB block, flush it and read it back.
2. Probe the active Unix endpoint as its numeric owner UID and as the other
   worker UID. The owner connects; the other worker receives `EACCES`.
3. Submit an old-term request and verify that the durable provider term stays
   at 100 and the existing writer can still flush.
4. Claim epoch 2 for `beta` at term 101 with `alpha` as the previous owner.
   Harbor's term provider calls `retire` before the backend advances placement.
   A subsequent write and flush through the already-open old block descriptor
   must fail with an NBD/storage error (`EIO`, `ENOTCONN`, `ESHUTDOWN`, `ENXIO`
   or `ENODEV`).
5. Verify the old endpoint is gone, disconnect the old device and attempt a
   real `nbd-client` reconnection to that endpoint. The connection must fail
   and leave the device unused.
6. Start `beta` through the real provider's `ensure` call. Verify that `alpha`
   receives `EACCES` for the new endpoint and that `beta` can connect. On the
   replacement kernel device, read the acknowledged old block, verify the
   rejected stale block is still zero, then flush and read a new unique block.
7. Verify another old-term request is rejected without changing term 101 or
   stopping the replacement. Stop the replacement through the provider,
   disconnect its device and read the raw image directly. The old and new
   acknowledged blocks must match and the rejected block must remain zero.

The two worker endpoints use different numeric UIDs, mode-0700 directories and
mode-0700 sockets. The shared image is writable only by their storage GID. No
user accounts or persistent system configuration are created.

## Cleanup and limitations

- The image, provider state, endpoint directories, wrappers and QEMU logs live
  under one newly created temporary directory. The finally path closes drill
  descriptors, disconnects only devices it connected, stops the recorded QEMU
  gateway and removes the temporary directory. Before sending `SIGKILL`, the
  backend checks the recorded PID, process start time and exact QEMU command,
  which includes the unique runtime path.
- The drill does not unload an already loaded NBD module or one it loaded.
  Unloading could affect another user; destroy the disposable VM to reset all
  kernel state. If cleanup fails, the command fails instead of claiming a clean
  result.
- Kernel NBD setup requires root. The kernel clients therefore run as root,
  while the independent endpoint authorization checks execute as the two
  unprivileged worker UIDs. These checks prove real filesystem mediation for
  new endpoint connections; they are not a boundary against a malicious root
  process on the VM.
- One VM supplies both worker clients and one storage gateway at a time. There
  is no independent storage host, network partition, CephX revocation, Ceph
  session blocklist, quorum takeover or hypervisor/Redfish power cut. The QEMU
  kill is the local storage fence.
- This run does not inject a lost claim response or exercise Harbor ingress,
  worker readiness or KV/document/SQL recovery. Existing provider and Ceph unit
  tests cover their protocol retries; production availability claims still
  require a dedicated multi-host drill with the actual storage and independent
  host fence.
- File-backed QEMU storage has different failure and latency behavior from
  Ceph RBD or EBS. Passing results qualify only the checks printed by this
  fixture on the selected kernel, QEMU version and work filesystem.

## RC1 local result, 2026-12-21

Three runs on disposable Ubuntu ARM64, Linux 7.3.0-10-generic, ext4 and
QEMU 11.0.3 produced [identical results](../benchmarks/results/2026-12-21-rc1-review/nbd.json).
The first attempt before adding a settling interval failed at initial attach
with EBUSY after the exclusive device check. The fixture waits 500 ms after
the check and still fails on any unsuccessful attach. Both devices returned
to zero capacity. No live cluster participated.

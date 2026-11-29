# Project scale-to-zero: design goals

The [self-hosted server](SELF_HOSTED_SERVER.md#project-sleep-and-wake) supports
opt-in idle closure of a project's SQL and document/KV stores. It releases
the handles, memory held by the stores and exclusive locks after active
operations finish. Authorized work wakes the project under a global limit
on simultaneous opens. The shared listener and identity state remain active.

In Harbor, an inactive database should be able to release its dedicated
worker's CPU and RAM while durable data and backups remain available. The
router, control plane, identity services, monitoring and storage retain
their own resource costs.

## Operator and plan controls

- Eligible paid Harbor plans should allow owners to disable automatic suspension per database and keep its worker active. Define plan defaults and idle-timeout ranges when the plans are designed.
- Self-hosted operators can choose an idle timeout or an always-on policy per project. Hosted plan policy applies to Harbor. Embedded applications control their own open and close lifecycle.
- Apply the lifecycle policy independently from persistence and resource quotas. A RAM-only database cannot preserve data through worker shutdown without writing a durable copy.

## Managed worker lifecycle

1. **Active:** The worker accepts operations subject to project authorization and resource limits.
2. **Draining:** After a configured inactivity period, stop admitting new work to the current worker while checking for active operations, transactions, snapshots, and work that requires the worker to remain available. A concurrent request must be handled without losing it: either cancel the drain safely or trigger a subsequent wake.
3. **Sleeping:** Stop the worker only after in-flight work is safely resolved and the engine's documented synchronization and close requirements are met. Retain database files and the metadata required to find them.
4. **Waking:** Coordinate concurrent wake requests so there is only one authorized owner of the database, restart the worker, recover and verify its data, then admit requests after readiness checks. Bound queueing and wait times; return an explicit retryable error if capacity or recovery is unavailable.
5. **Failed:** If startup, synchronization, or recovery fails, report a clear error and retain diagnostic state. Do not silently start an empty database or delete data to make the wake succeed.

The state machine, timeouts, allowed cancellation, persistent state, and retry rules require a detailed implementation design. A process lock alone is not sufficient proof of distributed ownership: if multiple hosts can manage a project, fencing and storage ownership must prevent two workers from writing the same database simultaneously.

### Multi-host ownership contract

Persist each project's placement and ownership epoch in a durable authority.
Serialize ownership changes for that project and carry the epoch through disk
attachment, worker readiness and routing. A new owner can open the store only
after the storage backend confirms that the previous host has lost write
access. If the old host is unreachable, the project stays unavailable until
the backend can confirm fencing. A drained worker acknowledges closure before
planned ownership transfer.

Use a block-storage provider with exclusive attachment and documented fencing
semantics compatible with the engine's filesystem contract. Run the
acceptance drill on two hosts sharing that provider. Partition the old host
from the authority while it retains disk access, then try to start the
replacement. Confirm the replacement waits, fence the old host, verify stale
writes fail and recover acknowledged operations on the new owner. Repeat
with an authority or worker restart during transfer. Measure the duration
of unavailability and the effect on neighboring projects.

The [EBS operator controller](../deploy/harbor/README.md) exercises the
stop, detach, attach and boot sequence against a simulated provider.
A software drill on two Debian hosts used a separate NBD endpoint for each
owner. After the storage host stopped the old export and released its
exclusive file lock, the replacement read the flushed block and wrote its
own. The old connection refused writes and the old endpoint refused a
new connection.

A second drill mounted ext4 on an NBD device and ran the service on each
host. Debian 12 hosted the export and the first worker. Debian 13 hosted
the replacement and connected to a fresh Unix endpoint through SSH. The
first worker acknowledged a KV write. The controller then killed only
the old test export, waited for its file lock to release and opened the
replacement export. The replacement recovered the acknowledged value and
acknowledged a new write. The first worker reported `outcome_unknown` for
a stale write attempt. The replacement saw no record from that attempt.
The drill used a disposable 32 MiB backing image. A subsequent private
fleet drill used the authenticated Harbor ingress, a Raspberry Pi 5
worker, AtlasServer as the replacement worker, and a disposable encrypted
store on ext4 over a RyzenServer NBD export. While the Pi's ingress
route was unavailable, the exclusive volume lock prevented a second
export and the Pi could still commit. After the dedicated test export
was fenced, a stale write through the Pi failed. AtlasServer recovered
both acknowledged KV values, the document and the SQL row through
Harbor, observed no stale write and acknowledged a new write. The
controller changed placement explicitly during the drill. A follow-up
run used the fleet controller's durable placement intent. It refused
an unconfirmed fence, reopened the pending intent after controller
reconstruction, then confirmed the next epoch before AtlasServer
served the recovered project.

The request-driven failover policy was also exercised with the Pi,
AtlasServer and the disposable RyzenServer NBD export. The ingress
route to the Pi was cut while a separate connection showed that the
Pi could still commit. The router recorded a transfer intent after
repeated connection failures. AtlasServer remained stopped until the
provider disconnected the Pi's export. The stale writer then failed
to commit, and AtlasServer recovered acknowledged KV, document and
SQL writes through the same ingress and acknowledged a new write.
The controlled interval from the cut through the confirmed replacement
write was 30.56 seconds, including the deliberate fencing hold.

A planned cross-version handoff used the same three hosts. The router
held the transfer until its admitted Pi connection closed. The Pi's
worker stopped and unmounted the volume before the storage claim.
A request queued during the handoff returned the acknowledged value
on AtlasServer. The replacement also recovered the document and SQL
row and acknowledged a new write. Through the same ingress, a
neighboring project completed 85 requests without errors. The operation
took 15.20 seconds. The old and new binary SHA-256 prefixes were
`0c78fed3d219fa98` and `f269e398143b9d0f`.

A follow-up repeated the handoff and wrote KV, document and SQL data
with the newer binary. The same control socket then moved the project
back to the Pi at epoch 3. The older binary read the new data in all
three models and acknowledged another write through the same ingress.
The neighboring project was reachable after rollback. The rollback took
10.32 seconds in this single-project drill.

The quorum authority component keeps a duration-limited controller lease
and a separate, durable placement in etcd. A placement write checks the
controller term, lease ID and placement revision together. The lab uses
three members on AtlasServer, RyzenServer and AydinServer with mutual
TLS. It exercises leader loss, a controller handoff with a pending
intent, rejection of the former controller's placement write and
recovery after loss of the majority. A separate drill used two Harbor
routers against that mutual TLS quorum. The standby refused requests,
the old relay closed after its controller lost quorum access, and the
replacement opened the same worker at the same epoch. A test provider
rejected a delayed same-epoch stop from the former controller.

A separate block-layer drill ran the persistent term fence on RyzenServer
in front of a disposable NBD export. A new provider process rejected a
lower-term stop at the same epoch. After the backend moved the export,
the Pi's direct write failed. AtlasServer read the data written before the
fence, found the attempted stale sector empty and wrote that sector itself.
The drill used a single storage host.

The combined drill ran two Harbor controllers with a three-host mutual
TLS etcd quorum and the persisted term fence on RyzenServer. The backend
first refused to revoke the Pi's export. AtlasServer did not attach the
volume and the Pi still acknowledged a write. After the backend fenced
the export, the harness discarded the claim reply and isolated the
first controller from quorum. The second reconciled the pending transfer
at epoch 2. The Pi's stale write failed and AtlasServer recovered the
acknowledged KV values, document and SQL row through Harbor ingress.
AtlasServer then acknowledged a new write. The provider rejected a
same-epoch stop carrying the former controller's term. The interval from
the dropped reply to the verified replacement write was 29.17 seconds.
This drill used one storage host.

A separate Ceph RBD drill used Ceph 18.2.8 containers on AtlasServer,
RyzenServer and AydinServer, with one monitor and one BlueStore OSD
per host. The replicated pool used three copies and required two
available copies for I/O. After stopping AydinServer's monitor and
OSD, RyzenServer exported the input bytes from an existing RBD image
and imported a new image. AtlasServer exported the new image and
matched its bytes. Both imports and exports used the RBD client.

A second three-host drill used a live librbd client on RyzenServer
holding an exclusive lock. Ceph blocklisted the old client session, and
the AtlasServer client acquired the lock and flushed a new write. The
old process was still running and its next write failed with
`ConnectionShutdown`. AtlasServer verified the old acknowledged data,
the absence of the rejected write and its own acknowledged data.

In a follow-up drill with AydinServer's monitor and OSD stopped, the old
worker's dedicated CephX identity authenticated immediately before
revocation. A fresh session using the removed identity then timed out.
A control session authenticated from the same host with an active
identity. Ceph blocklisted the already-open writer, which returned
`ConnectionShutdown` on its next write. The replacement recovered the
acknowledged data and committed a new write with two storage hosts
available.

A second already-authenticated client on the old worker successfully
wrote a disposable RADOS object after its CephX identity was removed
and the primary writer's session was blocklisted. It returned
`ConnectionShutdown` after Ceph blocklisted its own session. This
demonstrates that removing the identity and fencing the lock holder
leaves other established sessions able to reach storage. Harbor still
needs a storage provider that revokes the former worker's entire
project-scoped write path before confirming ownership.

A Ceph-backed NBD experiment confined both test writers to a private
QEMU export on RyzenServer. After stopping the export process and
blocklisting its sole Ceph session, both previously open NBD sessions
returned `ENOTCONN` on the next write. The replacement export read both
acknowledged writes, found the rejected writes absent and flushed a new
write. The storage pool spanned three hosts. The NBD gateway in this
experiment was a single process on one host.

The combined Harbor and Ceph drill used that export behind the Harbor
term provider, a three-host mutual TLS etcd quorum and physical Pi and
Atlas workers. After Harbor rejected an intentionally held fence, the
Pi acknowledged another write. With AydinServer's Ceph monitor and OSD
stopped, the test provider retired the old NBD export and blocklisted its
Ceph session. The harness dropped the claim response and isolated the
former controller from quorum. The replacement reconciled epoch 2,
reopened the KV, document and SQL data through Harbor ingress, rejected
the former controller's term and acknowledged a new write. The old
worker's post-fence write failed. The interval from the lost claim reply
to the confirmed replacement write was 51.67 seconds. This exercised a
test backend on one NBD gateway host.

The packaged gateway retirement helper and systemd template passed a
separate exercise on RyzenServer with the three-host Ceph pool. Harbor's
term provider invoked the helper and confirmed that the old service and
socket were retired before accepting the storage claim. Two established
connections failed to write afterwards. A replacement export verified
the prior acknowledged writes, the absence of rejected writes, and a
new flushed write. This exercise used one gateway host. Gateway-host
failover still requires an independently verified host fence.

In a cross-host gateway exercise, the Ryzen export and its NBD client
stayed alive after the fixture disconnected its management tunnel.
An independent Harbor term provider on AydinServer refused the
transfer while fencing was withheld. The test fence then revoked the
former gateway's dedicated CephX identity and blocklisted its sole
storage session. The backend lost its first reply after persisting
the new placement. A newer controller term confirmed epoch 2 without
executing the fence twice. The old client returned `ESHUTDOWN` on its
next write. The replacement export on AtlasServer read the prior
acknowledged bytes, verified that the rejected write was absent and
flushed a new write. The former gateway's host stayed powered on.
This exercise used a test fence adapter and a dedicated gateway
credential. The next drill exercised independent power fencing.

A follow-up used the packaged systemd export inside a dedicated Linux
VM with no host mounts. The gateway flushed data into the three-node
Ceph pool. Harbor rejected the transfer while the independent power
proof was unavailable. The external host-fencer then forced the VM
off through its hypervisor, confirmed the stopped state, and revoked
its CephX identity. The packaged retirement helper blocklisted the
recorded session. After a lost claim reply, a higher controller term
reconciled epoch 2 without repeating the power fence. AtlasServer
reopened the acknowledged data and flushed a new write while the old
VM remained stopped. This verifies full loss of the gateway VM.
Deployment on physical gateways still requires qualification of the
site's independent power controller.

#### Physical worker power cut with an operator-confirmed fence

A Raspberry Pi 5 served an encrypted KV shard on its NVMe ext4 volume.
The private replication endpoint drained writes, persisted the freeze
and issued an authenticated final checkpoint. The Mac replacement used
that checkpoint and the authenticated suffix to restore the two stores
under a separate key. It stayed offline until the operator physically
unplugged the Pi and SSH probes confirmed the Pi was unreachable.
The replacement then read all six acknowledged values and committed a
new write. After power was restored, the Pi reported a new boot ID.

Several recently copied fixture inputs, including the Pi's server
configuration and keys, were filled with zeroes after the interruption.
The Pi service could not start with those files. The test supplied the
original TLS and store keys from the Mac backup and a fresh test
credential. The original store and freeze marker stayed in place.
The restarted Pi read all six values and rejected a stale write with
`write_frozen`. The replacement retained its new write across a service
restart. The exercise checked a planned freeze before physical power
loss. Automatic gateway power control was exercised in the VM drill,
and the Redfish adapter was checked against a simulated BMC.

The manifest-driven rollout command exercised two local project routes
through Harbor ingress. It moved the canary before the second project,
then rolled both back in reverse order. In a cross-version run, workers
built from `245d0338` handed off to workers built from `7896c5a7`.
Both older workers reopened the KV, document and SQL records written
after the upgrade. The untouched project served nine reads without
error. This drill used local files. The earlier Pi-to-Atlas test
exercised one cross-version transfer on distinct hosts.

A two-project follow-up used distinct encrypted project volumes on
RyzenServer and two versions of the worker on Raspberry Pi and
AtlasServer. Harbor moved the canary first and waited for authenticated
readiness before moving the second project. The two moves took 25.29
seconds. Rolling both projects back in reverse order took 19.66 seconds.
The older Pi workers reopened the KV, document and SQL data written by
the newer Atlas workers and each acknowledged another write. Untouched
projects behind the two ingress instances completed 298 and 297
read probes without errors. This drill used a single NBD storage host.

The systemd router wakes a local project worker on demand, probes project
readiness over hybrid TLS, and suspends idle workers after routed
connections drain. One controller owns a project while routing is active.
The EBS provider remains optional and requires its own qualification
before deployment.

## Correctness and resource requirements

- Follow the [storage and transaction contract](STORAGE_TRANSACTION_CONTRACT.md). Sleeping must not weaken durability, isolation, or recovery guarantees. In-flight writes with uncertain outcomes must not be retried as though they definitely failed.
- Active transactions and snapshots must follow their documented lifetimes. A worker cannot be stopped in a way that silently invalidates an operation or borrowed view. Future change streams, subscriptions, TTL jobs, backups, and scheduled work need explicit sleep/wake semantics.
- Authenticate and authorize wake requests at the appropriate boundary, and limit wake storms, idle churn, queue sizes, concurrent starts, and noisy projects.
- Share CPU fairly and enforce configured limits. Memory cannot necessarily be reduced instantly without failure; minimums such as 100 MB and limits such as 500 MB/1 vCPU are hypotheses until tested for a defined workload. Admission control is required if demand exceeds capacity.
- Live database files require a storage design with the engine's required filesystem and durability semantics. An object-storage service may hold files or backups but is not assumed to be a PostgreSQL-style or custom-engine live filesystem.
- Make idle periods, always-on options, wait behavior, and cold-start expectations visible to project owners when those features exist.

## Acceptance evidence

Before advertising this feature, test simultaneous first requests, a request during draining, worker and control-plane crashes, restart during recovery, full storage, project isolation, active transactions and snapshots, queue limits, and recovery from backups. Verify that disabling automatic suspension keeps the worker active through the idle deadline. Measure p50/p95/p99 warm and cold latency, resource use, sleep/wake time, and failures for varied data sizes and workloads. Report the shared overhead and per-database resources. Process-kill tests alone do not prove power-loss safety.

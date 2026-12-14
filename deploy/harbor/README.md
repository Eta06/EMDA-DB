# Harbor worker lifecycle

Harbor runs the managed service on our own Linux fleet. Use the systemd
worker controller for a single host. Install the repository's
`emda-server@.service` template and provision a dedicated, bounded ext4
mount for each project. Give each instance its own credentials, TLS
identity, data volume and loopback port. Run one router per project. Give
the controller permission to start and stop only that project's unit.

```json
{"project":"library","max_volume_bytes":5000000000,"timeout_seconds":60}
```

Save this as a mode `0600` project configuration and set
`preferred_worker` to `local` in the router configuration.

```sh
PYTHONPATH=./sdk/python python3.15 deploy/harbor/route.py --systemd \
  ./project.json ./route.json ./private/library.sock ./harbor-locks
```

The controller confirms the unit's process state and the router checks
authenticated database readiness before forwarding requests. The
[scale-to-zero evidence](../../docs/SCALE_TO_ZERO.md) records the independent
storage drill for a cross-host transfer.

## Economy (free tier) workers

Economy projects serve KV requests with optional documents and SQL. The
worker unit limits memory to 64 MiB with no swap. Install
`emda-server-economy@.service` next to the ordinary template; it is the same
hardened unit with `MemoryMax=64M`, `MemoryHigh=60M`, `MemorySwapMax=0` and
`MALLOC_ARENA_MAX=2`. Ordinary projects keep `emda-server@.service` and its
limits.

Keep the 60 MiB pressure threshold when sizing workers. In the
[concurrent TLS trials](../../benchmarks/results/2026-12-13-tls-memory-high)
with one CPU of quota, the median worker peak was 60.48 MiB with the
threshold and 64 MiB without it. Monitor `memory.events`, `memory.peak`
and `cpu.stat` alongside request latency. A low process RSS alone misses
file cache pressure. Budget for ingress and clients separately.

The [systemd wake drill](../../benchmarks/results/2026-12-13-harbor-worker-limits)
checked the worker limits before and after automatic shutdown. All eight
simultaneous wake requests succeeded in that run. The worker exited while
ingress and the router remained available.

Give the project an `economy_data_bytes` quota in its `server.json`. That one
setting turns on the economy defaults: group commit for independent writes,
the reclaim reserve, and admin-triggered reclaim with no extra quota. The
data directory starts empty and is prepared on first open; a directory that
holds anything else is refused and left untouched, never converted.

```json
{"id":"free-123","max_in_flight":20,"data_log_bytes":8388608,
 "sql_log_bytes":1048576,"max_live_keys_per_store":16384,
 "economy_data_bytes":268435456,"credentials":[...]}
```

The worker's TLS certificate must be a server certificate
(`basicConstraints=critical,CA:FALSE`); the ingress rejects a CA certificate
used as a server certificate, and every request then fails as `unavailable`.

Set `"economy": true` in the router's project configuration so it manages
`emda-server-economy@<project>.service`:

```json
{"project":"free-123","max_volume_bytes":536870912,"timeout_seconds":60,"economy":true}
```

When usage approaches the quota, writes are refused before it is full so a
reclaim always fits. Reclaim with an admin credential (the server chooses
every path, one reclaim runs at a time, the project answers `busy` by default
and other projects keep serving):

```json
{"op":"economy_reclaim","grant_bytes":0}
```

A larger `grant_bytes` needs `economy_reclaim_max_grant_bytes` in the
project's configuration. Optional overrides, normally left unset:
`economy_group_commit`, `economy_reclaim_reserve` (both default `true`).

The admin request uses its original deadline when it closes admission
and waits for active requests to finish. If that deadline expires before
admission closes, the server returns `timeout`. If it expires while
draining, the server restores admission and returns `busy`. In either case
no new generation is staged. Once staging starts the operation can finish
after the client disconnects. Check the resulting state before retrying.

### Waiting for reclaim

By default a data request that reaches storage during a reclaim gets
`busy` immediately. For clients that can tolerate a brief pause, set
`"economy_reclaim_wait_ms": 250` on the worker project alongside
`economy_data_bytes`. The range is 0–500 ms, with zero disabling the wait.
Keep this below the client's timeout, allowing time for the operation itself.

At most eight authorized KV, document or SQL requests per reclaim can
wait for storage. They hold connection and project admission slots, plus
any SQL and transaction permits already acquired. The separate [admission budget](#economy-admission)
for followers defaults to 50 ms. A full queue, an expired wait
budget or an unsuccessful reclaim returns `busy` to a waiting request.
A request whose own deadline expires while waiting gets `timeout`.
Neither outcome submits that waiting request's mutation. A waiter can
proceed only on the generation published by that reclaim, while it is
still open. The server never resends a write. The guarantee applies at
storage admission. A request still queued for a SQL or transaction permit
can first reach storage after a rollback and run normally.

This setting does not queue administrative wake or reclaim requests.
It does not change the cold-open queue. If the client loses a response,
check the resulting state before considering another mutation.

### Economy block cache

Each open economy project can retain up to 8 MiB of verified base checkpoint
blocks by default. To reduce that allowance to 1 MiB, set
`"economy_block_cache_bytes": 1048576` alongside `economy_data_bytes` in the
worker project configuration. The server accepts integer byte counts from
0 to 8388608. Zero disables this cache. A block larger than the allowance
is still read and verified but is never retained in the cache.

The limit applies again on wake, restart and reclaim. It excludes the
checkpoint directory, filesystem cache, in-flight reads and other worker
memory. Keep the worker memory limit in place. A smaller cache can increase
repeat read latency. Compare [embedded measurements](../../benchmarks/results/2026-12-12-embedded-reads#paired-maintenance-test)
with the workload on your host. Omit the setting before rolling back to a
worker that does not recognize it.

### Experimental point reads

For workloads dominated by random lookups of small values, the following
project settings opt into smaller checkpoint read groups.

```json
{
  "economy_data_bytes": 67108864,
  "economy_inline_values": true,
  "economy_block_cache_bytes": 0,
  "economy_point_reads": true
}
```

The option defaults to false. Enabling it requires inline values, the
reclaim reserve (on by default) and an explicit zero block cache. A fold
or reclaim can place values up to 64 bytes in the base checkpoint.
Changing the read policy alone does not rewrite existing files.

Groups target 4 KiB and isolate entries spanning a page boundary.
The reader falls back to the default 32 KiB target above a 128 MiB
checkpoint to bound directory growth. On Linux an optional extra file
descriptor per index lets point reads suppress read-ahead independently
of scans. The policy is reapplied on wake, restart and reclaim.

[Embedded experiments](../../benchmarks/results/2026-12-13-page-groups)
showed lower read volume for random lookups, a larger directory and
slower scans in some comparisons. Check memory, wake latency, quota
headroom and scan time on your own workload before enabling it. Remove
`economy_point_reads` before rolling back to an older worker.

### Economy documents

Documents are off by default. Set `"economy_documents": true` next to
`economy_data_bytes` to serve collection creation and document insert, get,
replace and delete. Configuration without economy data refuses the setting.
Roles and scopes apply as on ordinary workers: creating a collection needs an
unscoped admin credential, and a scoped credential reaches only the
collections listed in its `document_collections`.

Documents and KV values share one quota and one reclaim. A mutation that does
not fit returns `limit` and applies nothing. Plan for these differences:

- Every document mutation has its own log append and synchronization. Group
  commit covers KV writes only.
- The default reclaim reserve counts the final value per key in a document
  batch. A replacement still grows the log. Reclaim recovers obsolete log
  space, and inline values can require additional space until a fold.
- A delete appends to the log and can also return `limit`. Reclaim and retry.
  If nothing is reclaimable and the delete still fails, raise
  `economy_data_bytes` and restart the worker.
- Concurrent changes to the same document can return `conflict`. Read the
  document again before retrying.
- Turning the setting off keeps stored documents on disk and in the quota but
  refuses every document request. Delete unwanted documents first.

Only the byte quota bounds economy data: `data_log_bytes` and
`max_live_keys_per_store` do not limit it. A [64 MiB Linux test](../../benchmarks/results/2026-12-12-economy-documents-64m/README.md)
with 12,000 documents and 12,000 KV entries peaked at 45.65 MiB without swap.
The test synchronized eight requests on wake. Seven received `busy` each
time. Retry that explicit response with bounded backoff. A disconnect or
unknown write outcome requires checking the resulting state first.

### Economy SQL

On servers supporting `economy_sql` (0.7 onward), enable it independently
of documents. The following fields belong to a single project in `server.json`.

```json
{
  "economy_data_bytes": 134217728,
  "economy_documents": true,
  "economy_sql": true
}
```

SQL is off by default. Use the same `sql` and `sql_read` requests, table
grants and row filters as on ordinary projects. A table and a document
collection may share a name. Their data, metadata and indexes use separate
keys. Neither a collection grant nor a KV prefix grants SQL access. SQL
shares the data log, quota, reclaim and backup with the other operations.
There is no separate `sql/` directory. Disabling SQL keeps its data on disk
and counted against the quota. Preserve the configuration with your backups.

### Economy admission

Only one statement runs at a time per economy project. SQL and document
requests share four active transaction slots and a 4 MiB staging budget.
When SQL is enabled, the statement and transaction queues each hold up to
eight waiters. Each request has one combined budget for both queues.
It defaults to 50 ms. Set `economy_admission_wait_ms` to 1–500 only with
`economy_sql: true`. Remove this field before downgrading to 0.9.0.
The request deadline always takes precedence. A full queue or an expired
queue budget returns `busy`. A request that reaches its own deadline
returns `timeout`. Neither response from admission submits a mutation.
Requests waiting here hold no storage lease. KV skips both queues. The
project-wide in-flight cap still applies across all requests.

For example, a statement can hold the SQL permit while waiting for a
reclaim. If the project allows a 250 ms reclaim wait, a second statement
may exhaust the default admission budget before reaching storage. Set
`economy_admission_wait_ms` to 250 only if the application can tolerate the
extra latency. Queue and reclaim waits can add up. Include both in client
timeout planning, plus execution and network time. Longer waits also keep
project slots and connections occupied, including for document operations.
No setting increases queue capacity or retries a request.

For SQL-enabled economy projects the admin `project_status` response adds
`economy_admission`. It includes the effective `wait_ms` and two groups
of refusal counters, `statement` for SQL and `transaction` for SQL and
documents. Each reports `full` for queue capacity, `expired` for the shared
budget and `deadline` for the request deadline. `sql_storage_busy` counts
SQL requests refused with `busy` at storage acquisition after admission,
including unavailable transition slots. These are cumulative per project
since process start, across idle closes and reclaims. Read differences
between samples. The counters are sampled independently and exclude
execution errors. The existing `requests.busy` covers only the outer
project in-flight cap.

Statements allow up to 16 columns, 512 bytes per text
value, 32 inserted or mutated rows, 64 returned rows, 512 visited rows,
128 sort rows, groups, distinct values or subquery values, 1,024 tokens
and expression depth 16. The response must also fit the server frame.
A quota refusal returns `limit` without applying a partial statement.
As with ordinary remote SQL, use table constraints such as `UNIQUE` at
creation. This request path refuses standalone `CREATE INDEX` and
`DROP TABLE`. Packed SQL requires an ordinary project.

## Private fleet controller

Run the router with `--fleet` for projects whose storage provider can fence
one worker and attach the same volume to another. Provision a single
controller with durable local storage for its private lock and state directory.
The router selects `preferred_worker` on first allocation and wakes the
recorded owner thereafter.

For a planned version handoff, install the replacement binary on the
target worker with a compatible on-disk format and client protocol.
Start the router with `--fleet --control-socket ./operator/library.sock`
in addition to its usual arguments. Create the `operator` directory
with mode 0700 under the router account.

```sh
python3 deploy/harbor/fleet_lifecycle.py project.json ./harbor-locks move beta \
  --router-control ./operator/library.sock --control-timeout 120
```

The router finishes admitted connections and holds new connections within
their route timeout. It stops the old worker, confirms storage ownership
on the replacement, and checks authenticated readiness before admitting
traffic there. Harbor ingress and other project routes stay up. Set the
connection and client deadlines to cover the measured transition window.
Retry an interrupted control request with the same target. It reconciles
the durable intent if the original response was lost. The offline
`move` command can still be used after stopping the project router.

To stage a version handoff across projects, list the canary first in a
rollout manifest. Each entry identifies the destination worker and the
active router's private control socket.

```json
[
  {"project":"canary","worker":"beta","control":"/run/harbor/canary/control.sock"},
  {"project":"library","worker":"beta","control":"/run/harbor/library/control.sock"}
]
```

```sh
python3 deploy/harbor/fleet_rollout.py rollout.json --control-timeout 120
```

The command emits one JSON receipt per attempted project and waits for
authenticated readiness before moving the next project. An unconfirmed
move stops the sequence and returns a nonzero exit status. Inspect that
project's durable placement before retrying. Retry with the same
destination to reconcile an interrupted move. For a planned rollback,
use a separate manifest pointing at the prior workers after verifying
that they can open the current storage format.

```json
{
  "project":"library",
  "workers":{"alpha":"10.0.0.2","beta":"10.0.0.3"},
  "provider":"/usr/local/libexec/emda-storage-provider",
  "max_volume_bytes":5000000000,
  "max_authority_bytes":10485760,
  "timeout_seconds":60
}
```

The controller sends JSON on stdin with `project`, `action`, `worker`,
`epoch`, and `previous`. The trusted provider returns JSON with `owner`,
`epoch`, and boolean `active`. A `claim` must independently verify the
previous owner and revoke its write access before confirming exclusive
placement at the new epoch. It must leave the replacement stopped.
An `ensure` starts only the confirmed owner and a `sleep` confirms that
the worker stopped with placement intact. The provider must handle
duplicates and reject old epochs. A network failure alone cannot prove
fencing. The controller saves transfer intent before issuing a claim
and retries the same epoch after a lost response. The controller
privately probes the selected worker over authenticated TLS before routing.
The fleet controller and router emit single-line JSON operator audit events on
`stderr` (`project`, `epoch`, `worker`, `action`, `result`) for durable
transfer intents, confirmed or uncertain storage claims, and authenticated
ready routes without recording secrets or provider output. The durable
placement state remains authoritative if the logging sink is unavailable.

### Quorum-backed fleet routing

For two controller hosts sharing an etcd cluster, use the same project
configuration and authority namespace on both hosts. Give each controller
a distinct identifier and client certificate. Add an `authority` object to
each controller's fleet project configuration:

```json
{
  "endpoints": ["https://etcd-a:2379", "https://etcd-b:2379", "https://etcd-c:2379"],
  "cluster_id": "123456789",
  "prefix": "/harbor/v1",
  "controller": "controller-a",
  "ca_file": "/etc/emda/etcd-ca.pem",
  "cert_file": "/etc/emda/controller-a.pem",
  "key_file": "/etc/emda/controller-a-key.pem",
  "lease_ttl_seconds": 45,
  "lease_margin_seconds": 5
}
```

Use the cluster's actual decimal ID and a private key file accessible
only to the controller account. Run the normal `--fleet` router on each
host. The local lock still protects its Unix socket. Quorum mode holds
placement in etcd and is exclusive with `max_authority_bytes`. Use it for
a new project or after a separately verified migration of the existing
placement and storage ownership record. The optional lease TTL and margin
default to 20 and 3 seconds. The margin must be at least 2 seconds and
smaller than the TTL, which is capped at 60 seconds.

The provider in quorum mode must accept a `controller_term` alongside the
storage epoch and return that term with its confirmation. On promotion
the router either asks the provider to `fence` the former controller at
the current placement or reconciles the pending `claim` at its recorded
epoch. A `fence` advances the accepted controller term without changing
the worker's active state. It accepts a null worker only for an
uninitialized placement at epoch zero. The provider must serialize its
state changes, persist the accepted term and reject lower terms before
acting, including on same-epoch `ensure` and `sleep` calls. It must still
independently revoke the old worker's write access before confirming a
new storage owner. The old provider response shape fails quorum admission.

Run the supplied term fence on the independent storage host as the only
entry point to the project's storage backend. A thin provider executable
on each controller can forward the JSON request to that host over an
authenticated operator channel.

```sh
python3 /opt/emda/harbor/term_provider.py /var/lib/emda/provider \
  /usr/local/libexec/emda-block-backend --timeout 15
```

Use a private state directory on durable storage. The wrapper synchronizes
the highest accepted term before calling the backend, and a backend child
holds the operation lock even if the wrapper process dies. The backend
must support the existing claim, ensure and sleep contract plus a
read-only `inspect` action for the current owner, epoch and active state.
It must wait for storage changes to finish before returning. The wrapper
converts provider `fence` to `inspect` and checks the returned placement
against the request. Keep the term directory across restarts and ensure
all controllers reach the same fenced backend instance.

The standby closes connections before forwarding. When the active
controller loses leadership, it closes its relays and invalidates
its cached route. Planned moves go through the active router's private
control socket. The `status` command can inspect placement from either
controller through a linearizable quorum read. Add `--router-control`
to inspect the router's local state and active connection count without
probing or waking its worker:

```sh
python3 deploy/harbor/fleet_lifecycle.py project.json ./harbor-locks status \
  --router-control ./operator/library.sock --control-timeout 3
```

The route snapshot reports `standby`, `busy`, `draining`, `retry`,
`uncached` or `cached`. A cached endpoint passed an earlier readiness
check in the current controller term. Use an authenticated data request
when a fresh end-to-end check is needed.

Add `--prometheus` to either fleet status command to collect placement
epoch and pending transfers or route state, active connections and
controller term. The checkpoint catalog's `status` command accepts
`--prometheus PROJECT` and emits recovery state, checkpoint age,
available bytes and per-store replication backlog. Unknown samples are
omitted. A checkpoint status that is unhealthy still emits its samples
and exits with status 2. Keep these metrics private to operators and
alert on missing samples as well as reported degradation. Install the
Harbor Python files together so the commands can load the formatter.

### Recovery and fleet alerts

Run status collection on the private operator host at least once per
minute. Use `--prometheus-file PATH` for atomic publication into a
Prometheus node exporter textfile directory. For the checkpoint command,
also pass `--prometheus PROJECT`. Run the collector under an identity
that can read the status files. An unhealthy checkpoint returns status
2 and publishes its metrics. If status collection fails before
publication, the old file retains its original collection timestamp.

```sh
python3 /opt/emda/harbor/fleet_lifecycle.py project.json ./harbor-locks status \
  --prometheus-file /var/lib/emda/metrics/library-placement.prom
```

Put the expected signals in a separate, operator-managed file on each
exporter. Omit signals that the host does not collect. The rule group
uses the scrape target's `job` and `instance` labels to distinguish
controllers and catalogs.

```prometheus
# TYPE emda_harbor_expected_signal gauge
emda_harbor_expected_signal{project="library",signal="placement"} 1
emda_harbor_expected_signal{project="library",signal="checkpoint"} 1
```

Load [the alert rules](prometheus-alerts.yml) in Prometheus. The
example job name is `harbor-operator`. The rules distinguish a missing
scrape or expired collection from an unhealthy recovery point, a large
replication backlog, low recovery capacity, a stuck placement transfer
and repeated worker readiness failures. Adjust the example durations
and thresholds to your recovery objectives and catalog capacity.

```sh
promtool check rules deploy/harbor/prometheus-alerts.yml
promtool test rules deploy/harbor/prometheus-alerts.test.yml
```

#### Deliver Harbor alerts to an operator receiver

Configure Prometheus to forward firing and resolved alerts to your
Alertmanager. For services on the same private operator host, a static
Alertmanager target can use loopback:

```yaml
alerting:
  alertmanagers:
    - static_configs:
        - targets: ["127.0.0.1:9093"]
```

Route the Harbor alerts to the operator's HTTPS receiver. The following
example is for a dedicated Alertmanager. On a shared Alertmanager, add
the receiver to the existing route tree and match the Harbor scrape
job. Store the webhook URL and bearer credential in separate private
files readable by Alertmanager.

```yaml
route:
  receiver: harbor-operators
  group_by: [alertname, project]
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h
receivers:
  - name: harbor-operators
    webhook_configs:
      - url_file: /etc/alertmanager/harbor-webhook.url
        send_resolved: true
        http_config:
          authorization:
            credentials_file: /etc/alertmanager/harbor-webhook.token
```

For a private CA, set `http_config.tls_config.ca_file` to its path.
See the [Alertmanager configuration reference](https://prometheus.io/docs/alerting/latest/configuration/).

Run the isolated [delivery drill](../../scripts/tests/harbor_alert_delivery.py)
with a server build and the three monitoring binaries. It starts its
own loopback daemons and temporary receiver. The real two-minute
checkpoint alert must reach the authenticated receiver, retry after a
503, and resolve after Harbor verifies and publishes a checkpoint.

```sh
python3 scripts/tests/harbor_alert_delivery.py target/debug/emda-server
```

Run the drill with the versions you intend to deploy. On Debian the
binaries can be passed as `--alertmanager prometheus-alertmanager
--node-exporter prometheus-node-exporter`. Validate delivery to the
organization's actual receiver separately and record receipt of both
states.

The 2026-11-29 Linux ARM64 drill used Prometheus 2.53.3, Alertmanager
0.28.1 and node exporter 1.9.0. The authenticated receiver accepted the
retry 127.26 seconds after the drill began waiting for the alert and
accepted the resolution 1.40 seconds after checkpoint retention. Both
notifications carried the original alert fingerprint.

For a local operator inbox, install [the systemd unit](../systemd/emda-harbor-alert-inbox.service)
and [receiver](alert_inbox.py) on the alert host. Provision the TLS
certificate, key and URL-safe bearer token in the credential paths named
by the unit. Point the Alertmanager webhook at
`https://127.0.0.1:19443/notify` and trust the provisioned certificate.
Keep the listener on loopback. The receiver commits a bounded group to
its private inbox before acknowledging delivery. Duplicate deliveries
of the same alert occurrence and state use the same row.

```sh
journalctl -u emda-harbor-alert-inbox.service
```

The durable SQLite inbox is at
`/var/lib/emda-harbor-alert-inbox/inbox.sqlite3`. The journal reports
accepted alerts and their firing or resolved state.

On AydinServer, the dedicated receiver accepted a firing alert after
127.46 seconds and a resolution 2.01 seconds after the controlled
checkpoint metric returned to ready. The two events used the same
fingerprint and survived restarting the inbox service. The acceptance
run used a dedicated Prometheus and Alertmanager with test metrics.

To enable request-driven automatic failover, add this optional policy to
the private fleet route configuration:

```json
"failover": {
  "workers": ["alpha", "beta"],
  "unreachable_seconds": 15
}
```

List the preferred worker and at least one eligible replacement. When a
worker fails to start or pass its readiness probe, the router checks
whether the confirmed owner still accepts TCP connections. Failover
requires repeated connection failures for the same owner and epoch,
spanning the configured interval, and no active routed connections. A
worker whose TCP port is reachable can still be unready, for example if
its TLS credentials need attention.

The router records a transfer intent to the first eligible replacement
and passes the claim to the provider for fencing. Requests remain
unavailable while fencing is unconfirmed. An interrupted controller
reconciles the recorded epoch on the next request. The replacement
receives traffic after both the storage transfer and authenticated
readiness succeed. The confirmed replacement remains the routed owner
when the former owner becomes reachable again.

The Raspberry Pi to AtlasServer test used a dedicated NBD test provider on
RyzenServer. The restart regression terminates the controller after the
provider records a claim and checks recovery of the same epoch.
With `max_authority_bytes`, the authority directory must be a private
dedicated mount. AydinServer verified that a missing mount refuses a
transfer and that remounting preserves the last owner. For deployment,
qualify the chosen storage and controller failover topology before
promising availability across infrastructure failures.

### Ceph RBD gateway retirement

Use the [gateway service template](../systemd/emda-rbd-gateway@.service)
for a private QEMU NBD export on the storage gateway. Install QEMU
with RBD support. For each project and worker, provision
`/etc/emda/harbor/rbd/<project>.<worker>.env` with `EMDA_RBD_IMAGE`
set to `pool/image` and `EMDA_RBD_CLIENT` set to its CephX client ID
without the `client.` prefix. Install the matching `.ceph.conf` and
`.keyring` files beside it. systemd supplies those credentials to a
separate dynamic user for each export unit. Expose
`/run/emda-rbd-<project>.<worker>/volume.sock` only over the authenticated
worker channel. Each worker must reach storage solely through its
assigned export and must lack direct Ceph credentials and access.

The storage backend is the only component that may start the export
units. Keep them disabled at boot and start a replacement only after
the storage claim is authorized. Use a dedicated RBD image with
`exclusive-lock` and a single gateway watcher at a time. Keep the
backend's placement and retirement paths private and durable.

Create a mode-0600 JSON configuration for the gateway retirement helper
under the storage operator's account. Record the cluster ID with
`ceph fsid` and the image ID from `rbd info <pool>/<image> --format json`.
The fencing identity needs image inspection and OSD blocklist
permissions. Use the narrower export identity for QEMU.

```json
{
  "project": "library",
  "ceph_config": "/etc/ceph/ceph.conf",
  "ceph_name": "client.harbor-fence",
  "ceph_keyring": "/etc/ceph/ceph.client.harbor-fence.keyring",
  "fsid": "c042db97-a1f3-4780-867f-961e7f2e4f06",
  "image": "projects/library",
  "image_id": "a12b34c56"
}
```

Create an operator-owned executable at
`/usr/local/libexec/emda-rbd-claim-fence` that passes standard input to
the helper. Its retirement directory must be private and persistent.

```sh
#!/bin/sh
exec python3 /opt/emda/harbor/ceph_nbd_fence.py \
  /etc/emda/harbor/library-fence.json /var/lib/emda/rbd-retirement
```

```sh
python3 /opt/emda/harbor/term_provider.py /var/lib/emda/provider \
  /usr/local/libexec/emda-block-backend \
  --claim-fence /usr/local/libexec/emda-rbd-claim-fence --timeout 30
```

The term provider checks the current storage placement under its
project lock before calling the helper. The helper pins the Ceph
session in durable state, stops the previous systemd unit and confirms
that its socket is gone before blocklisting that session. If the
claim has already been applied, the term provider verifies that
placement and skips retirement on retry. Bound controller, storage and
readiness deadlines for the chosen deployment. Gateway-host failover
requires an independent fence for the unavailable host before another
gateway can serve this image.

For gateway-host failover, run the retirement helper on the independent
storage control host and pass `--host-fencer /absolute/path/to/fencer`.
The trusted executable receives the project, previous worker and epoch
in a JSON request with action `power_off`. It must power off the
previous gateway through an independently reachable management plane,
verify the stopped state and keep it fenced until deliberate
readmission. An already stopped and fenced gateway must be safe to
confirm again. Use a dedicated gateway machine or VM for this operation
so fencing one project cannot shut down unrelated projects.

On confirmation, the executable returns the same `epoch`, the previous
worker as `owner`, and `active: false`. An unverified power state must
fail the operation. The helper persists the old
Ceph session first and waits for the external confirmation before
blocklisting it. The replacement storage claim remains gated until
both actions succeed. A production host-fencer must be provisioned for
the site's hypervisor or hardware management interface.

#### Fence a physical gateway with Redfish

Run [redfish_host_fencer.py](redfish_host_fencer.py) on the independent
storage control host. Use one mapping per dedicated gateway. The
configuration file and BMC credential file must be owned by the
service identity, mode 0600 and singly linked.

```json
{
  "project": "library",
  "workers": {
    "alpha": {
      "origin": "https://library-alpha-bmc.example.internal",
      "system": "/redfish/v1/Systems/1",
      "uuid": "d89cdee0-9080-4fdc-964b-1a03b02b0bc6",
      "ca_file": "/etc/emda/harbor/bmc-ca.pem",
      "credentials_file": "/etc/emda/harbor/library-alpha-bmc.json"
    }
  }
}
```

The credential file contains `username` and `password` for a BMC
identity authorized to read that system resource and invoke its reset
action. The BMC certificate must identify the configured origin in its
subject alternative names. Set the physical system's power-restore policy
to `AlwaysOff` and restrict all other power-on paths to deliberate
readmission. Test the actual BMC and power policy on a dedicated spare
gateway before enabling production failover.

Use a trusted executable wrapper for `--host-fencer` on the Ceph
retirement helper:

```sh
#!/bin/sh
exec python3 /opt/emda/harbor/redfish_host_fencer.py \
  /etc/emda/harbor/library-redfish.json --timeout 20
```

Allow time for both the BMC operation and Ceph retirement in the outer
claim deadline. The wrapper validates the physical system's URI and UUID
before sending `ForceOff`, then requires two authenticated `Off` readings.
It can recover a lost reset reply by polling. A timeout, different system
identity, redirect or incompatible power policy leaves the claim pending.
See the [Redfish ComputerSystem schema and power enums](https://redfish.dmtf.org/schemas/v1/DSP0268_2025.3.html).

## Optional EC2/EBS controller

The operator controller runs `status`, `sleep`, `wake` and `move` for a
project on one encrypted, single-attachment EBS gp3 volume. AWS API state
provides the ownership evidence. Keep a single controller and use a private
local lock directory for every operation. Restrict EBS attachment and EC2
power changes for those resources to the controller's IAM role.

Use dedicated EBS-backed Linux instances and tag each candidate and the
volume with `emda:project=<project>`. Instances and volume share an
Availability Zone. Use `/dev/sdf` as the API attachment name and keep
`DeleteOnTermination` disabled. Resolve the block device by volume identity
inside Linux. Provision the filesystem once, mount it at the configured
project path at boot, and make the database unit require the mount. Configure
the server's dedicated-volume check to fail when the mount is absent. For
LUKS2, give both workers access to the project's unlock mechanism and set
`luks2_volume_uuid` in the service configuration.

Example controller configuration

```json
{
  "project": "library",
  "region": "us-east-1",
  "zone": "us-east-1a",
  "volume": "vol-0123456789abcdef0",
  "workers": ["i-0123456789abcdef0", "i-123456789abcdef01"],
  "max_volume_gib": 5,
  "timeout_seconds": 240
}
```

```sh
mkdir -m 700 ./harbor-locks
python3 deploy/harbor/ebs_lifecycle.py ./project.json ./harbor-locks status
python3 deploy/harbor/ebs_lifecycle.py ./project.json ./harbor-locks sleep
python3 deploy/harbor/ebs_lifecycle.py ./project.json ./harbor-locks wake i-0123456789abcdef0
python3 deploy/harbor/ebs_lifecycle.py ./project.json ./harbor-locks move i-123456789abcdef01
```

Sleep stops the current worker and leaves its disk attached. A move waits
for EC2 to report the old worker stopped, detaches normally, waits until
the EBS volume is available, attaches to the stopped replacement and confirms that
attachment before boot. An inconclusive stop leaves the replacement
powered off. Inspect `status` after an ambiguous provider response and
retry the intended action. Route traffic only after the new worker's
authenticated health probe succeeds. An EC2 `running` result describes
instance power state.

Provider simulation covers authorization of resource identity, exclusive
attachment, rejection of an inconclusive fence and retries after lost
responses. The live EBS drill still needs a disposable project with two
instances. On that fixture, write a unique record, move the project, wait
for TLS readiness, verify the record on the replacement and confirm the
old instance is stopped and detached. Repeat with interrupted controller
calls and a guest that fails to shut down within the deadline. See the private routing entry point below.

[AWS attachment reference](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-attaching-volume.html)
and [AWS detachment reference](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-detaching-volume.html).

## On-demand routing

Run one router per project with Python 3.15 and the repository's Python SDK
available on `PYTHONPATH`. The router holds the same exclusive volume lock
as the lifecycle CLI. It wakes the attached owner on the first connection,
or attaches to the configured preferred worker when the volume is free.
It opens the route after an authenticated hybrid TLS status check confirms
the worker has opened the project on a bounded volume. The client's TLS
connection then passes through unchanged.

Put the Unix socket in a controller-owned directory and authorize project
access before opening it. Use a dedicated admin credential for the readiness
probe and keep its token in a private file. Use matching server names on
that project's workers.

A route configuration file has mode 0600 and contains these fields.

```json
{
  "preferred_worker": "i-0123456789abcdef0",
  "port": 7443,
  "idle_seconds": 300,
  "ready_timeout_seconds": 30,
  "max_connections": 16,
  "connection_seconds": 30,
  "server_name": "library.internal",
  "ca_file": "/etc/emda/library-ca.pem",
  "probe_token_file": "/etc/emda/library-probe.token",
  "probe_credential": "routing-probe"
}
```

The router uses separate time budgets. `connection_seconds` limits the
wait for a route (including a planned transfer), the drain before a
planned move, and the lifetime of a relay once connected. Each stage
starts its own timer. If the drain expires, the controller leaves the
current route in place and does not start the move. Worker lifecycle
operations have their own timeouts. `ready_timeout_seconds` covers the
readiness probes for one worker, including pauses between attempts.
A late success cannot populate the route cache.

These checks cannot retract bytes already sent or cancel a provider
operation already in progress. A caller that loses a write response
must still treat the outcome as unknown.

For worker leaf revocation checks on readiness, set
`"check_server_crl": true` in `route.json` and use a Python SDK that supports
the option. Include the trusted CA certificates and a complete, signed PEM
CRL from the worker leaf issuer together in `ca_file`. Replace this bundle
atomically before expiry. Each readiness attempt loads the file again.
A missing, expired or invalid list or a listed leaf prevents readiness.
For intermediate revocation as well, set `"check_server_crl_chain": true`
in `route.json` and deploy the matching [Python SDK](../../sdk/python/README.md#checking-the-server-certificate-against-a-revocation-list).
Provide the root and both issuer lists in the same PEM bundle. This
enables chain checking even if the leaf flag is false. Both flags default
to false. An older SDK cannot perform a probe with an unsupported option.

The router does not recheck cached routes or existing connections. Clients
connecting through the tunnel must enforce their own verification policy.
For ingress-to-worker connections configure `worker_crl` separately.

```sh
PYTHONPATH=./sdk/python python3.15 deploy/harbor/route.py \
  ./project.json ./route.json ./private/library.sock ./harbor-locks
```

Set `idle_seconds` to `null` to keep the worker running after its first
wake. The idle timer waits for all admitted connections to finish.
A failed route closes the client connection so normal SDK error and
unknown-outcome handling still applies. A live route uses the current
owner. To move it to another machine, drain the router, run the existing
`move` command, and restart the router with the new owner in service.

### Choosing when to stop a worker

For bursty projects, consider a shorter project
[`idle_timeout_ms`](../../docs/SELF_HOSTED_SERVER.md#project-sleep-and-wake)
than the router's `idle_seconds` after converting units. For example,
30,000 ms and 300 seconds let storage close during a quiet minute while
the listener stays available. A longer gap can stop the process. The
two clocks track different events, so the interval is approximate.

Measure both idle memory and time through the first authorized operation.
In one [Linux experiment](../../benchmarks/results/2026-12-13-tls-first-use/)
the first TLS provider call after process start cost about 49 ms. A
[storage-only wake](../../benchmarks/results/2026-12-13-installed-wake/)
avoided repeating that cost. Process stop releases more memory. Choose
the timeout using actual request gaps and your deployment's wake budget.

## Authenticated ingress

Build `emda-server` with the `server` Cargo feature. Start its ingress
mode with `emda-server harbor-ingress /etc/emda/harbor/ingress.json`.
Clients use the ordinary EMDA-DB SDKs, with the ingress address, DNS name
and CA. The ingress checks the version, project, credential digest and
expiry before opening a router socket. For project KV and document requests
it also checks the role and dataset scope before taking a route permit.
A denied key anywhere in a batch rejects the whole read with `forbidden`
without connecting to the worker. A conditional KV mutation requires read
and write access. Fixed KV groups still accept only get, put and delete.
Project status, usage, explicit wake and economy reclaim require an
unscoped admin at both layers. An authenticated ping still reaches the
worker so it can verify the credential there.

For scoped SQL, ingress parses the statement with the ordinary parser
limits and checks the role, permitted tables, query shape and whether
writes are allowed by the filter policy. It also checks statement roles
for unscoped non-admin callers using `sql`. Unscoped `sql_read` and
unscoped admin SQL go straight to the worker after authentication.
The worker always checks its own policy and parser limits, including the
stricter economy limits. Only the worker applies row predicates to data.
Do not rely on an ingress-only row filter. To change a tenant predicate,
disable the credential and drain existing requests before replacing
both copies of the policy. A successful role check does not guarantee
that a query will run or avoid a worker wake.

For admitted requests the ingress verifies the worker's certificate and
name through the router and sends the original request.
Both TLS legs require X25519MLKEM768 and AES-256-GCM. The worker checks the
original credential and enforces its role and dataset grants on every
operation. Configure the same project credentials at the ingress and
workers. The routing probe credential may stay worker-only.
When upgrading from 0.9.0, check both policy copies before switching
ingress. A narrower ingress grant can now reject requests that an older
ingress forwarded. A narrower worker grant can
still reject a forwarded request after wake. For a grant, update workers
first. For a revocation, remove ingress access first and update workers
too, including those reachable directly.

Reusing an SDK session saves client handshakes. Ingress still opens
a worker connection per request so idle clients cannot pin a worker.
The router sets `TCP_NODELAY` on that connection to avoid delaying
small TLS writes. See the [worker identity comparison](../../benchmarks/results/2026-12-13-harbor-worker-identity/)
for the measured differences across test certificates. For multiple
known keys on one unsharded project, [`kv_get_many`](../../docs/SELF_HOSTED_SERVER.md#reading-known-kv-keys-together)
shares one handshake and one captured read state.

```json
{
  "bind": "0.0.0.0:7443",
  "tls_cert": "/etc/emda/harbor/ingress.pem",
  "tls_key": "/etc/emda/harbor/ingress-key.pem",
  "max_connections": 32,
  "timeout_ms": 45000,
  "credentials_file": "/etc/emda/harbor/credentials.json",
  "credentials_poll_ms": 1000,
  "projects": [
    {
      "id": "library",
      "socket": "/run/emda-harbor/library/library.sock",
      "router_uid": 991,
      "max_in_flight": 8,
      "server_name": "library.internal",
      "ca_file": "/etc/emda/harbor/library-ca.pem"
    }
  ]
}
```

Run the ingress under a separate Linux account from the controller. Set
`router_uid` to the controller's actual numeric UID. Give the two accounts
a dedicated socket access group and add its numeric GID as `ingress_gid`
in the router JSON. Create the socket's parent directory with the
controller as owner, that group, and mode `2710`. The router creates the
socket with mode `0620` in group mode. Keep the controller's IAM credentials,
volume locks, and probe tokens controller-only. The supplied
`emda-harbor-ingress.service` expects user `emda-ingress` and
supplementary group `emda-route`. Install it under `/etc/systemd/system`
and replace the example UID and group with the deployment's values.
For a local same-account fixture, omit `router_uid` and `ingress_gid`
and use a mode `0700` socket directory.

The ingress policy uses the same `{"projects":[...]}` credential file
format as the worker. Publish each policy as an atomic file replacement.
The ingress reloads it on SIGHUP or a detected change. A missing or invalid
snapshot disables ingress authentication until a valid snapshot loads.
SIGHUP also [reloads the client-facing certificate and key](../../docs/SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
independently of policy. Check both log results. Polling leaves TLS alone.
Restart ingress to change its trusted worker CA. Restart systemd workers
to refresh their TLS credential copies.

### Worker root rotation

For a planned change with both roots still trusted, stage the new worker
chain and [check its name and key](../../docs/SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
against the overlap and new-only bundles. Update both router readiness
and ingress trust to accept both roots. Restart the services that cache
those files and verify a read through ingress with the old worker.
Deploy the new chain and key, restart workers that use systemd credential
copies and confirm a fresh read through each route. Then remove the old
root from both trust policies, restart again and repeat the reads.
Plan for interruptions during restarts.

[Rotation tests](../../benchmarks/results/2026-12-13-package-recovery/rotation/README.md)
showed that sending SIGHUP to ingress alone left the retired worker
root trusted. A successful worker reload could still leave routes
returning `unavailable` when an intermediate was missing.

### Worker certificate revocation

In each ingress project entry, optionally add
`"worker_crl": "/etc/emda/harbor/library-issuer.der"` alongside `ca_file`.
Use one complete DER-encoded CRL signed by the issuer of that worker's
leaf certificate. Use a regular file up to 1 MiB readable by ingress.
Explicit null, unreadable files and malformed DER prevent route setup.
Omitting both CRL fields leaves revocation checks disabled.

For a root → intermediate → worker chain, configure both paths on the route.

```json
{
  "worker_crl": "/etc/emda/harbor/library-issuer.der",
  "worker_issuer_crl": "/etc/emda/harbor/library-root.der"
}
```

The intermediate signs the first list covering worker leaves. The root
signs the second covering the intermediate. Use the root as the trust
anchor and have the worker present its leaf and intermediate. The second
field requires the first. Supply distinct issuer names and one complete
DER list per file, each subject to the same 1 MiB cap. Rustls checks all
non-anchor certificates on the verified path. Unknown status fails the
handshake. A directly root-signed leaf has no intermediate to check.
This mode does not enforce a particular chain length. During issuer
rotation, a pair of lists may not cover both hierarchies. Stage a matching
chain and list pair per route and plan a coordinated switch.

This setting belongs to ingress. The [router readiness probe](#on-demand-routing)
uses its own `check_server_crl` or `check_server_crl_chain` setting and PEM bundle.

With a CRL configured, ingress disables worker TLS session resumption.
A revoked leaf, unknown status, expired list or invalid list signature
fails the worker handshake before forwarding the request. The caller
receives `unavailable`. Check a real read through ingress after deployment.
Startup alone cannot confirm that the list matches the worker issuer.

Protect the files against rollback. Stage all required lists together
and restart ingress before expiry. SIGHUP does not reload worker trust.
Run the [CA date check](../../docs/SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
on every worker trust bundle. Supply a regular CA file. Ingress checks
every configured CA at startup and on fresh worker handshakes. A single
out-of-date CA blocks the route even when another CA would verify the worker.
Remove retiring CAs and restart ingress before the first expiry.
For KV groups, include the same policy on every shard of active and replacement
layouts. A new layout reads its own files when activated. Rewriting a
same-generation candidate does not refresh the running layout. Older
ingress versions reject unknown fields, so retain compatible configurations
for rollback and account for the loss of revocation checks on downgrade.

Connection slots, deadlines and frames are bounded. Client handshake and
credential submission have at most five seconds. Before the ingress sends
an application request, an unavailable route or failed worker TLS check
returns `unavailable`. A failure after sending starts can return
`outcome_unknown`. The ingress never retries a request. Allow the SDK
deadline to cover the ingress deadline and response window when possible.
A worker start may continue after a client connection expires.

Each authenticated project has its own `max_in_flight` limit, held
through sending the response. The default on a shared ingress is half the
global connection limit. A saturated project returns `busy` before
opening the router socket. Unauthenticated TLS connections still share
the listener's connection budget.

## Restore economy data from an encrypted backup

An economy backup is `emda-server encrypted-backup` of the stopped project's
`data/` directory. `encrypted-restore` recovers the shared log for KV,
documents and SQL in plaintext. Economy mode also needs a managed
checkpoint selection. `rebuild-economy-data` creates it.

Run both commands as the worker's service account, with the worker stopped.
The restored project directory must be private (mode `0700`) and its `data/`
directory must not exist yet. Do not pass `--store-key-file`; economy data has
no store encryption.

```sh
install -d -m 700 /srv/emda/restored/free-123
emda-server encrypted-restore free-123.emda \
  /srv/emda/restored/free-123/data /etc/emda/keys/archive.key
emda-server rebuild-economy-data /srv/emda/restored/free-123/data
```

For a Linux LUKS2 project, verify placement before restoring plaintext.
Append `--luks2-volume-uuid UUID` to the rebuild command using the trusted
`luks2_volume_uuid` from project configuration. The command checks the
directory's mapper and all three restored files before writing. Without
the option it performs no mapper check. Keep the mount stable during recovery.

Use the final absolute path as seen by the worker for both commands,
including inside a container. The checkpoint selection records an absolute
path. Moving it to another mount point can leave storage unavailable.
A byte-only copy of a Linux V3 log can also lose its commit witness in
the `user.db.commit.v3` extended attribute. Keep the original archive
and restore again at the intended path. For a host without V3 support,
follow the [portable restore procedure](../../docs/SELF_HOSTED_SERVER.md#portable-single-log-restore-08-development).

Start the restored project with the original document and SQL settings.
Check known records in each enabled model before routing clients to it.

The command accepts only a private directory holding exactly `records.log`,
`commit.state` and `store.lock`, with a commit boundary equal to the log
length. It verifies the whole log, writes `base.emda-cp` and
`checkpoint.selection`, and leaves the three restored files unchanged. It
refuses symlinks, hard links, other content, an existing selection, a held
store lock, a reclaim marker, native encrypted logs, damaged data and
unacknowledged tails. It repairs nothing.

If it fails or is interrupted, keep the archive, discard the restored `data/`
directory and restore again. A second run on the same directory is refused.

Limitations:

- Nothing else may open the directory between the restore and the end of the
  rebuild. The initial checks release the store lock before the engine takes
  it again.
- Temporary spill files can use up to eight times the log length plus 1 MiB
  inside `data/`, in addition to the new checkpoint.
- Key buffering is limited to 4,096 keys or 1 MiB per chunk. This is not a
  total process memory limit. Three [million-key Linux rebuilds](../../benchmarks/results/2026-12-13-tls-point-concurrency#offline-rebuild-at-64-mib)
  succeeded under 64 MiB without swap. Each reached the cgroup limit,
  including file cache. Measure larger histories separately.
- The log is read several times, so the run time grows with its length.
- The rebuilt store has one base checkpoint and no delta runs, so its disk
  usage can differ from the source. `economy_data_bytes` must hold the log
  and the checkpoint. If writes return `limit`, reclaim or raise the quota.

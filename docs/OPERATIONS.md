# Operating ordinary and economy projects

Use this checklist alongside the [server reference](SELF_HOSTED_SERVER.md),
[Harbor deployment guide](../deploy/harbor/README.md) and
[version policy](VERSIONING.md). These steps assume a single authoritative
writer. Replicated and sharded layouts require their own cutover protocol.
Do not point a replacement worker and the original worker at the same files.

## Before a change

1. Record the binary digest and version, project ID, current route and
   owner, active profile and flags, quota, filesystem, mount and the last
   confirmed application write. Record key identifiers without logging
   credentials or key contents. Keep the previous executable and a private
   copy of its configuration and access policy.
2. Block new writes at the application, drain existing sessions and wait
   for outstanding operations to resolve. An application timeout is not
   proof of rollback. Reconcile uncertain requests against the application
   journal before establishing a recovery boundary.
3. Disable automatic wake or withdraw the route and confirm the old process
   is stopped. For shared workers, schedule the outage for every affected
   project. Capture an offline archive using the appropriate row below.
   Preserve the original directories. Copy archives to independent storage,
   record hashes, and protect decryption keys separately. Restore once
   into an isolated destination and compare application state before cutover.
4. Set a downtime budget from measurements on comparable data. Include
   verification, index rebuilds, any reclaim, cold open and recovery checks.
   Measure free bytes on the volume including simultaneous old and new
   copies, spill and independent archives. A byte quota is not a free-space
   reading. Plan a fallback if the new worker cannot open.

| Source | Capture and restore | Rollback boundary |
|---|---|---|
| Ordinary KV, documents and SQL | [Project archive](SELF_HOSTED_SERVER.md#back-up-and-restore-an-entire-project) binds the data and SQL members. Validate both together. Supply the source key for native encrypted stores and a separate destination store key on project restore. | Keep the old project pair and its matching key and binary together. Never roll back one member independently. |
| Economy KV, with optional documents or SQL | [Single data archive and rebuild](UPGRADE_DRILL.md). Restore to the final data directory under a new project root, then run `rebuild-economy-data` offline. The destination log is plaintext. Enforce private access and volume policy. | Preserve the original root and absolute checkpoint path. Restore the matching flags. A KV-only reader cannot validate hidden document or SQL state. |
| Harbor routing | Preserve router and worker configuration, tenant binding, credential policy and ownership epoch. Use the [fleet lifecycle procedure](../deploy/harbor/README.md) for ownership changes. | Revalidate the owner and fence the losing worker before changing any route. Never reinstate an old epoch by copying a routing snapshot. |

## Cutover and rollback

Start the candidate without public traffic. Verify the expected binary, project
ID, TLS peer, authorized and denied reads, and application probes for each
enabled model. Check deleted keys, document schemas, SQL counts and indexed
lookups. Reopen and check again. Test writes on a disposable restored copy.
After routing traffic to the candidate, record the first acknowledged write.

- Before admitting new writes, a rollback can return to the untouched old
  generation. Stop the candidate, verify the original ownership, policy
  and mount, then start the previous worker and repeat the read checks.
- Once the candidate has acknowledged writes, returning to the previous
  snapshot would lose them. Stop admission, preserve both generations and
  obtain a verified export or application replay covering every later
  acknowledgement. Require operator approval of any unrecoverable interval.
  Keep the project offline if the authoritative state cannot be established.
- If a rebuild fails, retain the archive and start again in a fresh destination.
  Never delete a reclaim marker, truncate a tail, or rename a sibling to
  force startup. A marked exchange requires the engine's recovery checks.

## Rotate access

For [file-backed credentials](SELF_HOSTED_SERVER.md#live-credential-updates),
publish a complete file by atomic replacement. Add a new ID at the same or
narrower scope on the worker, then on ingress. Check each reload result and
test the new ID through the real route. Move clients. Revoke the old ID at
ingress, then on the worker. Verify refusal using a separate connection and
a previously established session. A request authenticated before revocation
can finish. Drain sessions first if the boundary must be strict.

A rejected worker reload can leave its old credentials active. A malformed
ingress policy disables authentication. Repair the policy on disk and check
both layers before restarting. Static inline credentials require a coordinated
configuration change and restart. Token rotation does not rotate a store or
archive encryption key. Keep old keys available for retained backups.

## Monitor and escalate

Use project status for storage state and admission, and project usage for
capacity and worker measurements. A request through Harbor can start a
sleeping worker. Observe systemd and cgroup state independently to confirm
zero running processes. Record each project's admitted, busy and rate-limited
request deltas, p50/p99/max latency by operation, queueing, quota and reserve,
available volume bytes, maintenance failures, restart count, memory events,
last verified archive and last successful restore time. Sample peaks across
wake and maintenance. A process RSS reading excludes part of the cgroup cost.

| Signal | Operator response |
|---|---|
| Busy bursts | Separate cold opens, SQL admission and reclaim windows. Bound concurrency and use jittered backoff within the application's deadline for confirmed refusals. Keep uncertain writes out of retry queues. |
| Limit or low disk | Check request size, configured limits, quota reserve, and filesystem space. Deleting a key also consumes log bytes. Test a grant-zero reclaim in a maintenance window. An increased grant needs room for both generations. |
| Outcome unknown or connection loss after send | Record request identity and time, stop automatic retries, verify durable state and reconcile concurrent changes. A current read alone cannot prove who wrote a value. |
| Mismatch, unresolved ownership, failed verification, repeated OOM or I/O errors | Withdraw affected traffic. Preserve logs, markers, witness, mount information and last verified backup. Escalate to the storage owner with redacted events and the exact build. Resume only after recovery and application reconciliation. |

## Choosing a wake queue

Each queued wake holds a connection and a project slot. Keep capacity
available for warm projects and status checks. Start from the maximum
simultaneous cold projects, then cap the queue by the remaining connection
budget and the number of opens that can finish before request deadlines.
Keep the concurrent open and weight limits within the worker memory budget.
Test with real recovery sizes and check the slowest accepted request.

In the [128-project stress test](../benchmarks/results/2026-12-12-project-bursts/max-projects),
increasing the queue from 4 to 128 eliminated first-read refusals but
increased the slowest response from 52 to 207 ms. The test deliberately
used every connection. Its queue size is unsuitable as a general default.

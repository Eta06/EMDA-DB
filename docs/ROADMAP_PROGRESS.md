# Roadmap progress on 2026-11-28

The project aim covers all eight [roadmap steps](ROADMAP.md). The current
validation sequence prioritizes the macOS and Linux baseline, durable
storage and bounded recovery, and document correctness. One physical power
cut has been performed on one configuration, a Raspberry Pi 5 with NVMe on
ext4, during acknowledged atomic writes. Off-host restores of both an
ordinary `Store` backup and an encrypted archive have been demonstrated.

| Step | Area | Progress | Basis and remaining evidence |
| --- | --- | ---: | --- |
| 1 | Correctness and foundations | 100% | 120 of 120 milestone items. Includes the contract audit of Harbor acknowledgement, rejection, unknown outcomes, and worker handoff. Contract alignment remains a standing requirement. |
| 2 | Durable storage and core operations | 100% | 183 of 183 milestone items. AtlasServer verified bounded maintenance and restore on the worker volume. RyzenServer independently enforced a backup capacity and restored an authenticated archive from AtlasServer. AydinServer verified the dedicated authority capacity and remount behavior. |
| 3 | Document model and queries | 100% | 116 of 116 milestone items. Authenticated document operations, cross-project denial, OS isolation and document recovery after a fenced worker transfer are verified. |
| 4 | Embedded SQL subset | 100% | The four [SQL milestone](ROADMAP.md#priority-3-relational-and-sql-interfaces) areas are covered for the [documented subset](SQL_SUBSET.md): typed CRUD and planning; joins, aggregates, indexes, transactions and diagnostics with bounded cost-based access selection; schema migrations and scalar/composite referential actions; and derived tables, bounded recursive CTEs and immediate outer-row correlation. Wider SQL grammar and further optimizer work remain open. |
| 5 | Secure service and project isolation | 100% | The documented service exit criteria passed. AtlasServer verified sleep/wake, separate users and credentials, cgroups, ingress admission and full-volume isolation. The [fleet drill](SCALE_TO_ZERO.md#multi-host-ownership-contract) fenced the Raspberry Pi writer and recovered acknowledged KV, document and SQL data on AtlasServer. The controller recovered a pending claim after a process kill. Qualification of a production HA topology is tracked in Step 7. |
| 6 | Performance and scalability | 60% | The comparative benchmark milestone has evidence. Profiling, durable group commit, hardware acceleration and scheduling each have partial evidence. Start Step 6 with the [pgrust benchmark](BENCHMARKS.md#step-6-priority-benchmark-pgrust). Full workload and project-level scaling remain open. |
| 7 | Replication and operations | 97% | Cross-host recovery covers independent backups and time-based selection of authenticated checkpoints. Followers resume from independent durable cursors. The Pi-to-Atlas automatic failover recovered acknowledged writes after the RyzenServer export fenced the Pi. A planned cross-version handoff kept ingress live and completed a queued request on Atlas while a neighboring project completed 85 requests without errors. Checkpoint health reports age, follower progress and available capacity. Fleet audit events record durable intents, claim outcomes and authenticated readiness. The quorum placement component passed a three-host mutual TLS test with a same-epoch controller handoff. Two routers exercised quorum leadership loss and same-epoch replacement through mutual TLS, with a test provider enforcing term rejection. The combined mutual TLS quorum and NBD drill withheld fencing, then dropped the claim reply and isolated the first controller. The replacement reconciled the same epoch and recovered acknowledged KV, document and SQL data while the provider rejected the former writer and controller. An older worker reopened KV, document and SQL writes made by the newer worker after a planned rollback. A three-host Ceph RBD pool recovered prior bytes and acknowledged new bytes with one monitor and OSD stopped. Ceph blocklisting rejected a stale librbd session while a new writer verified acknowledged data. With one Ceph monitor and OSD stopped, a fresh connection using the removed CephX identity failed while a control connection from the same host succeeded. A second previously authenticated session could still write a test object until storage fenced that session as well. A multi-project rollout and rollback moved two local projects between different versions through authenticated ingress, with KV, document and SQL writes preserved across rollback. The private control socket reports route state, leadership term and relay count without waking a worker. A staged cross-host rollout and rollback moved two encrypted volumes between the Pi and Atlas; both projects reopened KV, document and SQL writes on the older version and both neighbors stayed responsive. A Ceph-backed NBD gateway cut both retained client sessions. With a Ceph monitor and OSD down, the combined Harbor drill rejected the old worker, recovered the lost claim at the same epoch through quorum takeover, and verified acknowledged KV, document and SQL data plus a new write. The packaged systemd export and term-provider retirement gate passed a live Ceph test with two retained NBD sessions. An independent term provider verified recovery after loss of the former gateway's management channel, fencing its session and confirming the replacement on another host after a lost claim reply. Private Prometheus output covers route and placement status, recovery-point age, capacity and per-store replication backlog. The packaged external host fence passed a full gateway VM power cut, refused an unverified power state, recovered a lost reply at the same epoch and preserved acknowledged data on the replacement host. Site-specific physical power control, broader operational monitoring and sharding remain open. |
| 8 | Broader features and tooling | 10% | Query-plan explanations and recovery guidance partially cover one of five proposed differentiators. Recommendations, migration analysis and resource-aware tooling remain open. |

Steps 1–3 count checked bullets in the [foundation and storage](FOUNDATION_FOLLOW_UP.md)
and [document](DOCUMENT_FOLLOW_UP.md) checklists, including both drills
that were previously deferred. Their combined count is 419 of 419 (100%). Each item has equal
weight in that count. Steps 4–8 are estimates from roadmap milestones with
one point for demonstrated delivery, half a point for a tested subset, and
zero for design or prerequisites. Step 4 also uses quarter points, so that a milestone
with most but not all of its listed areas tested counts 0.75. The projects have different scope and the
percentages are neither effort estimates nor release-readiness gates.

### Service and operations boundary

The private-fleet test used the software NBD provider and a single durable
authority. Step 7 covers a production storage and controller failover
topology, replicated data, recovery objectives and release operations.

The [benchmark catalog](BENCHMARKS.md), [isolation design](PROJECT_ISOLATION.md),
[scale-to-zero design](SCALE_TO_ZERO.md) and [storage contract](STORAGE_TRANSACTION_CONTRACT.md)
describe the evidence and boundaries in more detail.

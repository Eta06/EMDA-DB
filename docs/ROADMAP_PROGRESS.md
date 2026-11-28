# Roadmap progress on 2026-11-28

The project aim covers all eight [roadmap steps](ROADMAP.md). The current
validation sequence prioritizes the macOS and Linux baseline, durable
storage and bounded recovery, and document correctness. One physical power
cut has been performed on one configuration, a Raspberry Pi 5 with NVMe on
ext4, during acknowledged atomic writes. An off-host restore of an ordinary
`Store` backup has been demonstrated. Other configurations, boundaries and
backup modes have not been tested.

| Step | Area | Progress | Basis and remaining evidence |
| --- | --- | ---: | --- |
| 1 | Correctness and foundations | 100% | 120 of 120 milestone items. Includes the contract audit of Harbor acknowledgement, rejection, unknown outcomes, and worker handoff. Contract alignment remains a standing requirement. |
| 2 | Durable storage and core operations | 99% | 182 of 183 items. Per-project ingress admission and graceful deadlines are verified. Persistent accounting for live stores, independent authority, backup retention and background jobs remains open. |
| 3 | Document model and queries | 100% | 116 of 116 milestone items. Authenticated document operations, cross-project denial, OS isolation and document recovery after a fenced worker transfer are verified. |
| 4 | Embedded SQL subset | 100% | The four [SQL milestone](ROADMAP.md#priority-3-relational-and-sql-interfaces) areas are covered for the [documented subset](SQL_SUBSET.md): typed CRUD and planning; joins, aggregates, indexes, transactions and diagnostics with bounded cost-based access selection; schema migrations and scalar/composite referential actions; and derived tables, bounded recursive CTEs and immediate outer-row correlation. Wider SQL grammar, further optimizer work and network service are future work. |
| 5 | Secure service and project isolation | ~99% | The [self-hosted service](SELF_HOSTED_SERVER.md) exposes KV, documents and SQL, and the [Harbor router](../deploy/harbor/README.md) manages Linux workers on our fleet. AtlasServer verified sleep/wake, per-project users and credentials, cgroups, and full-volume isolation. The [fleet drill](SCALE_TO_ZERO.md#multi-host-ownership-contract) fenced the Raspberry Pi writer and recovered acknowledged KV, document and SQL data on AtlasServer. Production placement, distributed ownership and persistent cross-job quotas remain open. |
| 6 | Performance and scalability | 60% | The comparative benchmark milestone has evidence. Profiling, durable group commit, hardware acceleration and scheduling each have partial evidence. Full workload and project-level scaling remain open. |
| 7 | Replication and operations | 20% | Local backup and restore, and offline format upgrades and imports, partially cover two of five milestones. The encrypted CLI now supports backup and restore byte budgets. Replication, failover, point-in-time recovery and rolling upgrades remain open. |
| 8 | Broader features and tooling | 10% | Query-plan explanations and recovery guidance partially cover one of five proposed differentiators. Recommendations, migration analysis and resource-aware tooling remain open. |

Steps 1–3 count checked bullets in the [foundation and storage](FOUNDATION_FOLLOW_UP.md)
and [document](DOCUMENT_FOLLOW_UP.md) checklists, including both drills
that were previously deferred. Their combined count is 418 of 419 (99.8%). Each item has equal
weight in that count. Steps 4–8 are estimates from roadmap milestones with
one point for demonstrated delivery, half a point for a tested subset, and
zero for design or prerequisites. Step 4 also uses quarter points, so that a milestone
with most but not all of its listed areas tested counts 0.75. The projects have different scope and the
percentages are neither effort estimates nor release-readiness gates.

### Remaining foundation acceptance

The last unchecked foundation item is persistent project-wide ownership
and resource accounting across live storage, independent authority, backups,
recovery and background jobs. The dedicated ext4 volume and cgroup protect
active workers. The archive CLI enforces per-operation byte limits.
A fleet-level accounting policy and enforcement across jobs remain open.

The [benchmark catalog](BENCHMARKS.md), [isolation design](PROJECT_ISOLATION.md),
[scale-to-zero design](SCALE_TO_ZERO.md) and [storage contract](STORAGE_TRANSACTION_CONTRACT.md)
describe the evidence and boundaries in more detail.

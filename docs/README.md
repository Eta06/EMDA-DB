# EMDA-DB documentation

## Plans and maintenance

- [Release plan and acceptance evidence](RELEASE_PLAN.md)
- [Upgrade and rollback drills](UPGRADE_DRILL.md)
- [Operations runbook](OPERATIONS.md) and [Linux packages](LINUX_RELEASE.md)
- [Roadmap](ROADMAP.md) and [milestone evidence](ROADMAP_PROGRESS.md)
- [Performance and feature ideas](PERFORMANCE_AND_FEATURE_IDEAS.md)
- [Maintainer handoff](MAINTAINER_HANDOFF.md) and [contributing](../CONTRIBUTING.md)
- [Versioning and compatibility](VERSIONING.md)

## Engine contracts

- [Architecture](ARCHITECTURE.md)
- [Storage and transaction guarantees](STORAGE_TRANSACTION_CONTRACT.md)
- [Document model and queries](DOCUMENT_MODEL.md)
- [SQL syntax and supported behavior](SQL_SUBSET.md)
- [SDKs and partition routing](../sdk/README.md)
- [Streaming retained-base specification](STREAMING_RETAINED_BASE_SPEC.md)

## Deployment and operations

- [Self-hosted server, replication and recovery](SELF_HOSTED_SERVER.md)
- [Reference deployment](REFERENCE_DEPLOYMENT.md)
- [Project isolation](PROJECT_ISOLATION.md) and [scale-to-zero](SCALE_TO_ZERO.md)
- [Harbor operations](../deploy/harbor/README.md)

## Benchmarks and validation

- [Benchmark guide](BENCHMARKS.md) and [comparison method](COMPARISON_METHOD.md)
- [Performance evidence](PERFORMANCE.md) and [feature comparison](FEATURE_COMPARISON.md)
- [Current benchmark reports and raw results](../benchmarks/results/)
- [Foundation failure matrix](FOUNDATION_FAILURE_MATRIX.md)
- [Independent test requests and reports](../external-test-requests/README.md)

## Organizing dated reports

Use the links above to locate the current contracts and evidence. When
moving older reports, start with one topic at a time. Check which
roadmap entries, handoffs and benchmarks link to each report. Move the
report and its linked artifacts together, update the inbound links and
reproduction commands, then check that both still work. Keep the original
revision and measurement date with the evidence.

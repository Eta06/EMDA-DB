# Open release risks after 0.8

Use this register with the [release plan](RELEASE_PLAN.md). Severity
describes the consequence of shipping a claim without evidence. A gap
in qualification does not establish that data was lost.

## Blockers for a production candidate

| Scope | Missing evidence | Requirement to close |
| --- | --- | --- |
| Durable writes on each advertised storage stack | [Process loss](DURABILITY_OBSERVER.md) leaves the kernel and device running. | Interrupt physical power on authorized disposable hardware with the observer on independent storage. Record device, firmware, filesystem, mount options, write-cache policy, recovery outcome and every ACK. Preserve failed images for review. |
| Public compatibility | [Compatibility baseline](COMPATIBILITY.md) covers specific builds, SDK signatures and requests. Some Rust types allow exhaustive matching. | Freeze the advertised interfaces and formats, catalogue intentional breaks, replay the consumer and old-reader checks against the final binaries. |
| Distribution | Linux 0.8 archives carry checksums. The [new provenance workflow](LINUX_RELEASE.md) still needs a live trial. [Lens](../apps/lens/README.md) uses an ad-hoc signature. | Verify both attestations independently and reject wrong identities. Before distributing a downloaded Mac app, qualify Developer ID signing, notarization and launch on a clean machine. |
| Isolation and recovery | Process-local ownership tests cannot establish remote fencing. Automated dependency checks do not cover access-control logic. | Review authorization, tenant boundaries, recovery ownership and secret handling on the exact candidate. Keep any unqualified providers out of the support matrix. |

Any confirmed loss of an acknowledged mutation, cross-project disclosure,
silent corruption, or success reported for an uncommitted operation stops
promotion. Retain a minimal reproducer, the failing revision, the fix and
a repeat on the release artifact. Resolve ambiguous writes by reading state
before making another change.

## High impact

- **Memory and service availability.** In [mixed trials](../benchmarks/results/2026-12-12-mixed-soak)
  an ordinary worker using tmpfs exhausted 64 MiB. A disk-backed workload
  has a different memory budget. Qualify the documented disk, concurrency
  and admission limits over longer runs. Include refused operations in
  availability results. During [the 15-minute trial](../benchmarks/results/2026-12-12-08-qualification)
  the economy worker returned 5,850 busy replies across reads and writes.
- **Read speed and cost.** The [million-key embedded comparison](../benchmarks/results/2026-12-12-embedded-reads)
  found slower repeated reads for default economy than SQLite at 64 MiB.
  The [wide mixed workload](../benchmarks/results/2026-12-12-kv-wide)
  measured a single timed round. Repeat with pinned builds, equal
  durability, matched data and client resource accounting before making
  speed or cost claims. Measure tail latency alongside throughput.
- **Accessibility.** Run the [Harbor checks](../apps/harbor/README.md)
  and [Lens checks](../apps/lens/README.md) on packaged builds. Resolve
  inconclusive contrast cases. Validate spoken state changes, keyboard
  focus, reduced motion and confirmation flows with assistive technology.
  Treat an inaccessible destructive-action warning as a blocker.

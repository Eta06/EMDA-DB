# 1.0.0-rc.1 work queue

The [release plan](RELEASE_PLAN.md) owns the six acceptance decisions.
The [risk register](RELEASE_RISKS.md) defines stop conditions. The release
owner reviews and integrates each lane. Link the exact revision, artifact
digest, test command, outcome and remaining limitations before checking a
box. Repeat affected checks after any candidate change.

## Parallel work before freezing the candidate

- [x] **Production · Harbor.** On Linux verify automatic stop, zero starts
  on denied KV, document, SQL and administrative requests, one observed
  worker on eight simultaneous authorized requests, then exact reads of
  all three datasets. [Passed on 41ce2e16](../benchmarks/results/2026-12-13-harbor-idle-grants/).
- [x] **Contracts · API owner.** [Pre-freeze checks passed at 64810519](COMPATIBILITY.md#pre-freeze-inventory-at-64810519). Record supported Rust features, SDK methods,
  wire shapes, disk formats and exclusions in [Compatibility](COMPATIBILITY.md).
  Pass old fixtures, public consumer and feature builds. Decide exhaustive
  enum and struct literal compatibility before freezing the surface.
- [x] **Durability · engine owner.** Pre-freeze coverage mapped in the [fault matrix](RC_DURABILITY.md). Map disk exhaustion, directory sync
  errors, corruption, crash points and fuzz coverage to reproducible tests.
  Resolve each loss, partial publication or misleading success.
- [ ] **Cryptography · security owner.** See the [evidence matrix](CRYPTO_QUALIFICATION.md). Inventory certificate, federation
  and release signers. Check [per-hop requirements](PROJECT_ISOLATION.md#post-quantum-migration-checks),
  rotation, encrypted volumes and restore. Identify external reviewers.
- [ ] **Distribution · Lens owner.** The [packaged checks](../apps/lens/README.md) passed on arm64 at
  `f71af4fb` with ad-hoc signing. At `42a5619d` a temporary ad-hoc copy
  with hardened runtime also passed runtime, accessibility and seal checks.
  Run [the verifier](../apps/lens/verify_distribution.sh) and repeat on the distribution build. Record keyboard, VoiceOver, permissions and clean-machine results.
- [ ] **Distribution · Harbor web owner.** Repeat the [automated and manual checks](../apps/harbor/ACCESSIBILITY.md) on shipped offline and live
  assets with keyboard, zoom, contrast, reduced motion and assistive technology.
  Verify safe recovery after failed or ambiguous maintenance operations.

## One pinned build after integration

- [ ] **Release owner.** Record clean source SHA, toolchains, features and
  artifact hashes. Run all CI suites and the dependency review. Record
  blocking and high-impact regressions with owners and reproducers.
- [ ] **Production · performance owner.** Run matched SQLite, PostgreSQL,
  Redis and MongoDB workloads using the [comparison harness](../scripts/benchmarks/kv_competitors/README.md).
  Record durability, transport, correctness, CPU, RAM, I/O and tail latency
  per workload. Compare both profiles and include startup and idle costs.
- [ ] **Durability · engine owner.** Repeat the mixed soak, failure matrix,
  independent restore and verified ACK replay on both profiles. Archive
  the complete outputs, including any busy or uncertain outcomes.
- [ ] **Production · isolation owner.** Verify tenant boundaries, scoped
  credentials, row filters, key handling and ownership fencing during
  transfer and recovery. Test both ordinary and economy deployments.
- [ ] **Upgrade · release owner.** On clean supported hosts install the
  packaged binary, run 0.8 and 0.9 upgrade, SDK skew, old-reader, rollback
  and encrypted restore checks. Confirm provenance and wrong-identity refusal.
  See [Linux release](LINUX_RELEASE.md) and [upgrade drill](UPGRADE_DRILL.md).

## External evidence and decision

- [ ] **Durability · hardware operator and release owner.** Schedule the
  [paired Pi drill](DURABILITY_OBSERVER.md#paired-pi-power-loss-evidence)
  once the binary is pinned. Verify both profiles against independent ACKs.
  Preserve failed media and record device, firmware and write cache.
- [ ] **Cryptography · independent reviewer.** Check the candidate's TLS
  downgrade refusals, key rotation, ML-DSA interoperability, wake time and
  memory results. Record findings and resolve blockers before security claims.
- [ ] **Distribution · signing owner.** Verify Developer ID, notarization and
  clean launch of the delivered Lens bundle. Verify signed Linux artifacts.
- [ ] **Release owner.** Cross-check every result against the same candidate
  and publish support boundaries and residual risks. Update only proven
  [acceptance items](RELEASE_PLAN.md), run
  `python3.15 scripts/check_versions.py --check-1-0` and hold promotion on
  any missing evidence or unresolved blocker.

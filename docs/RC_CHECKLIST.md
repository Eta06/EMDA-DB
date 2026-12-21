# 1.0.0-rc.1 work queue

The [release plan](RELEASE_PLAN.md) owns the six acceptance decisions.
The [risk register](RELEASE_RISKS.md) defines stop conditions. The release
owner reviews and integrates each lane. Link the exact revision, artifact
digest, test command, outcome and remaining limitations before checking a
box. Repeat affected checks after any candidate change.

The [21 December review](../benchmarks/results/2026-12-21-rc1-review/) records the current evidence,
including the shared-disk limitation of the two Pi cuts and signed Mac checks.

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
  [SDK chain revocation](../benchmarks/results/2026-12-14-sdk-chain-crl/) passed for Rust and Node on macOS.
  [Linux packaged checks](../benchmarks/results/2026-12-14-linux-sdk-tls/)
  passed for both at `797f118d`. Repeat on the signed candidate.
- [ ] **Distribution · Lens owner.** The [packaged checks](../apps/lens/README.md) passed on arm64 at
  `f71af4fb` with ad-hoc signing. At `42a5619d` a temporary ad-hoc copy
  with hardened runtime also passed runtime, accessibility and seal checks.
  Run `./test_app.sh --distribution TEAM_ID release/Lens.app` from `apps/lens`
  on the stapled build. Match the downloaded ZIP to the printed SHA-256. Record keyboard, VoiceOver, permissions and clean-machine results.
- [ ] **Distribution · Harbor web owner.** Repeat the [automated and manual checks](../apps/harbor/ACCESSIBILITY.md) on shipped offline and live
  assets with keyboard, zoom, contrast, reduced motion and assistive technology.
  The pre-freeze run passed 75 browser scenarios, including 850 forced-color
  edge samples across three engines, and 24 live-suite tests. Repeat on the
  candidate with real high-contrast settings and screen readers.
  Verify safe recovery after failed or ambiguous maintenance operations.

## One pinned source revision after integration

- [ ] **Release owner.** Record clean source SHA, toolchains, features and
  separate archive, executable and Lens hashes. Verify the six main push
  workflows and the separate recovery fuzzing run at that SHA. Follow the
  [unpublished candidate procedure](VERSIONING.md#qualifying-an-unpublished-10-candidate)
  and the [dependency review](#dependency-review).
  Record
  blocking and high-impact regressions with owners and reproducers.
- [ ] **Production · performance owner.** Run matched SQLite, PostgreSQL,
  Redis and MongoDB workloads using the [comparison harness](../scripts/benchmarks/kv_competitors/README.md).
  Record durability, transport, correctness, CPU, RAM, I/O and tail latency
  per workload. Compare both profiles and include startup and idle costs.
  [Unsigned c07758c6 rehearsal](../benchmarks/results/2026-12-13-installed-kv/)
  covers two payload sizes and fresh starts. The [balanced launch order
  replay](../benchmarks/results/2026-12-13-kv-order/) measured single-client
  variation at 64 B on that package. The [7d16ac5f rehearsal](../benchmarks/results/2026-12-13-pinned-kv/)
  completed all 144 balanced launches across both payload sizes and client
  counts. [Atomic insert CPU](../benchmarks/results/2026-12-14-atomic-cpu/)
  isolates timed writes from setup and readback across 50 deployments.
  Repeat on the signed candidate.
- [ ] **Durability · engine owner.** Repeat the mixed soak, failure matrix,
  independent restore and verified ACK replay on both profiles. Archive
  the complete outputs, including any busy or uncertain outcomes.
  The [development package soak](../benchmarks/results/2026-12-13-package-soak/)
  passed restart verification with six economy busy replies and none on ordinary.
  A [one-hour run with 64-key probes](../benchmarks/results/2026-12-14-wide-soak/)
  verified all 484 batch reads across both profiles. Economy reported
  seven busy replies. Successful updates reached 1.84 seconds.
- [ ] **Production · isolation owner.** Verify tenant boundaries, scoped
  credentials, row filters, key handling and ownership fencing during
  transfer and recovery. Test both ordinary and economy deployments.
  The [development transfer rehearsal](../benchmarks/results/2026-12-13-harbor-transfer-scope/)
  checked both profiles across ownership changes, process loss and idle wake.
  The [atomic transfer runs](../benchmarks/results/2026-12-14-atomic-upgrade/)
  checked scoped writes across both moves and after a worker kill.
  The [wide wake drill](../benchmarks/results/2026-12-14-harbor-wide-wake/)
  recorded 192 refusals without provider calls after idle stop and verified
  1,536 tenant-specific values after synchronized wake and overload.
  The [Linux arm64 handoff drill](../benchmarks/results/2026-12-14-harbor-handoff/)
  checked worker-side KV, document and SQL grant removal on both profiles.
  A pending read can occupy the only ingress slot during a handoff.
  The [single-slot test](../scripts/tests/test_harbor_transfer_drill.py)
  forces this overlap on both profiles and checks both workers directly
  for any part of the refused batch. Ten macOS repetitions and
  [ten Linux arm64 repetitions](../benchmarks/results/2026-12-14-wide-admission/#harbor-handoff-and-tls)
  passed.
  Repeat on the pinned build and qualify the actual fencing provider.
- [x] **Upgrade · release owner.** On clean supported hosts install the
  packaged binary, run 0.8 and 0.9 upgrade, SDK skew, old-reader, rollback
  and encrypted restore checks. Confirm provenance and wrong-identity refusal.
  The [7d16ac5f unsigned package](../benchmarks/results/2026-12-13-pinned-linux/) passed both upgrade paths and cross-host restores.
  The [4d329076 development package](../benchmarks/results/2026-12-14-atomic-upgrade/)
  also passed atomic write skew and old-reader checks against both releases.
  The [591d8749 package](../benchmarks/results/2026-12-14-package-sdk/) passed all 70 Python SDK tests without skips.
  The [de992a87 package](../benchmarks/results/2026-12-14-fold-upgrade/)
  rejected historical fold damage and passed both published upgrade paths.
  See [Linux release](LINUX_RELEASE.md) and [upgrade drill](UPGRADE_DRILL.md).

## External evidence and decision

- [ ] **Durability · hardware operator and release owner.** Schedule the
  [paired Pi drill](DURABILITY_OBSERVER.md#paired-pi-power-loss-evidence)
  once the binary is pinned. Verify both profiles against independent ACKs.
  Preserve failed media and record device, firmware and write cache.
  The [six process kills](../benchmarks/results/2026-12-13-observer-writer/README.md)
  and [atomic overwrite/insert trials](../benchmarks/results/2026-12-14-atomic-observer/)
  preserved the kernel and page cache. Repeat physical cuts on dedicated hardware.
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

## Dependency review

Use a clean checkout at the candidate commit with Python 3.11+ and
the stable Rust toolchain. Record the commit, Cargo version and output
together. CI checks the inventory offline after resolving the locked
Linux graph. Repeat with current advisories for the release decision.

```sh
set -eu
lab=$(mktemp -d)
git rev-parse HEAD > "$lab/commit"
cargo +stable --version > "$lab/cargo-version"
cargo +stable metadata --locked --format-version 1 --features server,packed-sql \
  --filter-platform x86_64-unknown-linux-gnu > "$lab/metadata.json"
echo "$lab"
python3 scripts/dependency_review.py --cargo-metadata "$lab/metadata.json" \
  --query-osv > "$lab/dependencies.json"
```

The optional network step sends public registry package names, ecosystems
and versions to [OSV](https://google.github.io/osv.dev/post-v1-querybatch/).
Omit `--query-osv` for inventory only. Exit 1 reports advisory matches.
Review each ID, affected version, deployed or tooling scope, fix and owner.
Rerun after changes. Exit 2 means incomplete evidence, including partial
responses. Require the report's `osv.checked` to equal the package count.
Keep the report and provenance. Raw Cargo metadata contains local paths.

For a packaged candidate, verify provenance first. With the exact tag
checked out and only the archive and SHA256SUMS in `RELEASE_DIRECTORY`,
run the following with the same metadata as above. This verifies the
archive, checks the packaged notices against the resolved graph and
records the archive, BUILD-INFO and executable digests before querying OSV.

```sh
python3 scripts/dependency_review.py --cargo-metadata "$lab/metadata.json" \
  --directory "$RELEASE_DIRECTORY" --tag "$(git describe --tags --exact-match HEAD)" \
  --commit "$(git rev-parse HEAD)" --source-date-epoch "$(git log -1 --format=%ct)" \
  --query-osv > "$lab/verified-dependencies.json"
```

Release CI retains the offline `release-dependencies` report separately.
Compare it to the online report after excluding the latter's `osv` section.
Keep both with the review record. The CI report itself is unsigned.
The [package rehearsal](../benchmarks/results/2026-12-14-dependencies/)
covered 214 registry versions and 67 Linux normal and build dependencies.
The [development rehearsal](../benchmarks/results/2026-12-13-dependencies/)
lists scope limits. Also review toolchains, CI actions, native and vendored
libraries, system packages, SDK build requirements, the installed Python
and TLS runtime, license obligations and the actual signed artifacts.

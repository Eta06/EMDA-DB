# Delivery plan from 0.5.0 to 1.0.0-rc.1

This is the delivery order for the
[engineering roadmap](ROADMAP.md). An item remains open until its acceptance
evidence is recorded. A version number does not establish production readiness.

Track individual owners and pass criteria in the [RC work queue](RC_CHECKLIST.md).

## 0.6.x — usable projects and recovery

The 0.6.0 publication was cancelled after a reclaim ownership race was
reproduced. Use 0.6.1 for the corrected code. The
[upgrade drill](UPGRADE_DRILL.md#recorded-run) ran against the exact tag.

- [x] Serve document collection creation, inserts, lookups, replacements
  and deletes on an explicitly enabled economy project. Test credentials,
  collection scope, schema rejection, quota, KV isolation, reclaim and reopen.
  Existing KV-only projects retain their configured access.
  See the [authenticated request tests](../src/bin/emda_server/project/economy_document_tests.rs)
  and [configuration guide](../deploy/harbor/README.md#economy-documents).
- [x] Exercise SQL, documents and KV on an ordinary TLS project through
  sleep, wake and restart. Compare acknowledged state with a separate model.
  Test a refused request and a concurrent wake. Verify idle resource release.
  The [Python integration test](../sdk/python/test_emda_db.py) acquires the
  released store locks, races ten TLS clients across three projects, checks
  isolation and verifies both server exits. This checks store sleep within
  the process. Harbor worker suspension requires a separate systemd drill.
- [x] Package a relocatable Lens application for macOS. Test a real connection
  after moving the bundle and verify that saved profiles contain no tokens.
  [Relocation and bridge checks](../apps/lens/test_app.sh) passed on
  Apple silicon with Python 3.15. Local signing does not cover notarization.
- [x] Ship Harbor Web with real project data only. Provide an empty first
  launch, import and comparison of actual worker exports, no embedded
  credentials, and responsive light and dark layouts.
  The [browser checks](../apps/harbor/tests/browser.py) passed at five widths.
  Offline Chrome opened ordinary and economy TLS exports in both themes.
  Two exports from the same economy project showed 33.7 KiB before reclaim
  and 9.16 KiB after, with unavailable memory readings left unreported.
- [x] Run a clean install, 0.5 upgrade and restore, SDK compatibility tests,
  release workflow checks and a resource-limited Linux run. Record unsupported
  combinations and migration steps in the release notes.
- [x] Publish the release with reproducible artifacts, checksums and links
  to measured results. Record which operating systems were exercised.
  The [Linux release job](https://github.com/Eta06/EMDA-DB/actions/runs/48977351496)
  exercised the unpacked binary over TLS. The [published archive](https://github.com/Eta06/EMDA-DB/releases/tag/v0.6.1)
  passed independent download and checksum verification. The upgrade drill ran
  on macOS arm64. See the [Linux workload](../benchmarks/results/2026-12-12-economy-documents-recheck).

## 0.7.0 — connected operations

[Experimental release](https://github.com/Eta06/EMDA-DB/releases/tag/v0.7.0)
at `aad4bbdd`. Both toolchains passed the
[release workflow](https://github.com/Eta06/EMDA-DB/actions/runs/48982547232).
The published Linux archive passed independent checksum verification and
[a mixed-data restore on Linux](UPGRADE_DRILL.md#published-linux-070-package).

- [x] Add a live Harbor control path for authenticated status, usage, wake,
  idle policy and audited maintenance with tenant isolation and recovery.
  The [local operator](../apps/harbor/README.md#live-operator-mode-07-onward)
  displays the configured timeout. Changes require a worker restart.
  [TLS and browser tests](../scripts/tests/test_harbor_live.py) exercise
  wake, grant-zero reclaim and project binding. Ambiguous responses require
  manual inspection before further maintenance.
- [x] Provide Lens with bounded KV browsing and edits, document CRUD and a
  SQL workspace. Require explicit destructive actions. Preserve ambiguous
  write outcomes instead of silently retrying. [Lens checks](../apps/lens/test_app.sh)
  include real TLS requests from the relocated bridge on both profiles.
  Manual interaction with the packaged UI remains a separate check.
- [x] Run SQL on both profiles with independent catalogs, data isolation,
  quota accounting, bounded result sizes and restart tests. Exercise the
  same API through SDKs. Compare query results against an independent oracle.
  [Five TLS suites](SQL_ORACLE.md) passed locally on macOS with Python 3.15
  against both profiles and SQLite. They cover restore, isolation and SQL
  correctness. Concurrency and memory acceptance remain separate.
- [x] Exercise the 64 MiB limit under concurrent TLS traffic, recovery and
  repeated updates. Measure client delays during maintenance and idle cost.
  [Mixed workload](../benchmarks/results/2026-12-12-economy-sql-64m)
  and [worker suspension](../benchmarks/results/2026-12-12-harbor-auto-idle)
  cover one project. Six writers overwrote a fixed set of 72 values while
  five grant-zero reclaims ran. The [result](../benchmarks/results/2026-12-12-economy-sql-64m/maintenance.json)
  recorded 113 busy replies and 344,906 acknowledgements. Subsequent tests cover fleet limits and larger data.
  Long-duration testing remains open.

## 0.8.x — scale and operational readiness

[Experimental 0.8.0](https://github.com/Eta06/EMDA-DB/releases/tag/v0.8.0)
at `09d5af8e` passed the [release checks](https://github.com/Eta06/EMDA-DB/actions/runs/49010979744).
The [downloaded archive](../benchmarks/results/2026-12-12-08-shipped)
passed the interrupted 0.7.0 upgrade, backward reader, cross-host
restore and independent observer checks. It requires newer glibc
symbols than the earlier Debian 12 lab image provides.

- [x] Record [operating procedures](OPERATIONS.md) for upgrade, recovery,
  credentials, monitoring, escalation and rollback for both profiles.
- [x] Transfer encrypted backups between macOS and Linux, test corrupt
  members and incorrect keys, and reopen both profiles. The [reverse
  restore](../benchmarks/results/2026-12-12-cross-host-restore) uses a
  new V2 identity for economy on macOS.
- [x] Reject stale KV edits in Lens on both profiles. Test four simultaneous
  writers and stale expectations for create, update and delete.
- [x] Measure [one million keys](../benchmarks/results/2026-12-12-scan-locality)
  through reclaim and partial rewrites. Record the bounded read-ahead trial.
- [x] Verify [ordered scans on an opt-in inline base](../benchmarks/results/2026-12-12-inline-scan)
  against every expected key and value with a 64 MiB limit.
- [x] Compare [small mixed KV workloads](../benchmarks/results/2026-12-12-kv-mixed)
  with [concentrated reads and overwrites](../benchmarks/results/2026-12-12-kv-hot)
  and measure [24 projects waking together](../benchmarks/results/2026-12-12-project-bursts).
- [x] Reconcile [concurrent interrupted writes](../benchmarks/results/2026-12-12-interrupted-writes)
  across all three data models after SIGTERM and SIGKILL in both profiles.
- [x] Exercise [stalled sessions, noisy neighbors and simulated ownership failures](../benchmarks/results/2026-12-12-project-bursts).
- [x] Run the [160k operation trial](../benchmarks/results/2026-12-12-kv-160k)
  with six profiles and [12 reclaims during mixed writes](../benchmarks/results/2026-12-12-mixed-reclaim).
- [x] Measure [4 KiB mixed KV in both engine orders](../benchmarks/results/2026-12-12-kv-4k)
  with client-inclusive cost bounds and [warm Python GET](../benchmarks/results/2026-12-12-kv-wire).
  SQLite retains lower p99 and CPU cost on this mixed workload.
- [x] Separate [embedded read and memory costs](../benchmarks/results/2026-12-12-embedded-reads)
  from TLS and driver overhead. Measure [warm delta reads](../benchmarks/results/2026-12-12-delta-get)
  independently. Default economy still trails SQLite on the 64 MiB base test.
- [x] Exercise [128 projects on one worker](../benchmarks/results/2026-12-12-project-bursts/max-projects)
  with two queue sizes, concurrent wakes, stalled clients and restart.
- [x] Verify a [200,000-key preload and 128,000 mixed operations](../benchmarks/results/2026-12-12-kv-wide)
  on both profiles and four other engines. This is one timed round per
  profile, with client-inclusive resource bounds.
- [x] Exercise large datasets, skew, deletions, repeated updates, compaction
  and sustained mixed traffic. Measure SQLite, PostgreSQL, Redis and MongoDB
  against comparable workloads. Pin builds and disclose durability, transport,
  dataset and cache state. Publish latency distributions, throughput, CPU,
  peak memory, disk traffic and correctness in the same reports.
  See the [six-profile comparison](../benchmarks/results/2026-12-12-kv-wide)
  and [five-minute mixed service trials](../benchmarks/results/2026-12-12-mixed-soak)
  on ext4. The ordinary worker exhausted 64 MiB with logs stored on tmpfs.
  These runs do not establish long-term stability or a performance lead.
- [x] Run [eight isolated worker processes](../benchmarks/results/2026-12-12-harbor-transfer)
  with claim reply loss, in-flight drain, process loss, idle and restart.
  [Stalled TLS replies](../benchmarks/results/2026-12-12-harbor-transfer#stalled-tls-responses)
  retain the project slot and leave neighboring projects available.
  This covers the local provider only.
- [x] Stop [128 open projects](../benchmarks/results/2026-12-12-project-bursts/max-projects#shutdown-with-all-projects-open)
  on one worker and verify all KV, document and SQL fixtures after restart.
- [x] Validate memory and worker admission for the supported local provider.
  [Eight workers wake together](../benchmarks/results/2026-12-12-harbor-transfer#correlated-wakes-under-overload)
  with overload, stalled clients, noisy neighbors and ownership transfer
  under failure injection. The separate 128-project drill covers shutdown.
  These checks do not establish distributed ownership across physical hosts.

## 0.9.x — compatibility and fault qualification

Track promotion blockers and high-impact limitations in the
[release risk register](RELEASE_RISKS.md).

- [x] Preserve [SDK method and wire fixtures](VERSIONING.md#client-compatibility-fixtures)
  and record a [compatibility baseline](COMPATIBILITY.md). These cover
  known clients without freezing every Rust API.
- [x] Exercise the [0.8.0 candidate](../benchmarks/results/2026-12-12-08-qualification)
  for fifteen minutes per profile with six clients, a shared disk,
  restart verification and 60 economy reclaims. Restore each profile
  directly after killing a released 0.7.0 writer with one reply unread.
- [x] Check the [surviving client recorder](DURABILITY_OBSERVER.md) with
  both profiles over loopback and [from a second host](../benchmarks/results/2026-12-12-08-qualification#surviving-external-client).
  A dedicated power-loss setup is still needed to qualify hardware.
- [x] Compile all ten distinct Rust library and server feature combinations
  at Rust 1.85.0. Exercise fixed-shard restrictions and incompatible
  project settings with and without packed SQL.

- [x] Exercise [persistent SDK and ingress version skew](UPGRADE_DRILL.md#persistent-sessions-and-harbor-version-skew)
  and previous readers on disposable copies before and after reclaim.
- [x] Repeat mixed traffic on the [published 0.8.0 binary](../benchmarks/results/2026-12-12-08-shipped/endurance)
  for an hour per profile and verify acknowledged state after restart.
- [x] Verify the [alpha Linux assets](../benchmarks/results/2026-12-12-09-alpha)
  with positive and negative provenance checks. Repeat the interrupted
  upgrade, cross-host restore and external process-loss tests.
The [published 0.9.0 package](../benchmarks/results/2026-12-13-09-shipped)
passed provenance, same-host restore and process-loss checks on Linux.
The [macOS identity measurements](../benchmarks/results/2026-12-13-identity-cost)
cover direct connections and storage wake with the server running.

Collect signed Linux evidence using the [unpublished candidate workflow](VERSIONING.md#qualifying-an-unpublished-10-candidate).
Consult the [RC1 evidence and decision record](../benchmarks/results/2026-12-21-rc1-review/) before changing a decision.
The [signed Lens replay](https://github.com/Eta06/EMDA-DB/actions/runs/50853023492)
resolved the Intel crash on the tested runner. Interactive accessibility,
independent security review, dedicated power cuts and production storage
fencing still require evidence.
Reopen affected decisions if the executable or supported scope changes.
Keep each item open until its evidence has been reviewed. Both RC and stable
release tags require all six decisions. Verify the license and notice
in each rebuilt package against its source revision. A change to these
files requires new package and provenance checks even when the server
executable has the same digest. Compare nested third-party notices against
the resolved crate sources when checking the rebuilt archive.

- [x] <!-- acceptance:contracts --> Freeze supported API, SDK, wire and storage contracts. Maintain fixtures
  for old readers, upgrades and rollback. Resolve unsupported combinations
  before advertising feature parity.
- [ ] <!-- acceptance:durability --> Run long mixed-load tests, crash and corruption matrices, disk exhaustion,
  directory sync errors, fuzzing, independent restore and controlled physical
  power-loss tests on dedicated hardware. Recheck ordinary and economy
  writes with an independent ACK observer and record hardware, filesystem,
  binary digest and recovery results. The [Pi 5 physical cut](../benchmarks/results/2026-11-26-physical-power-cut)
  verified 497 ordinary batches on 45e457c6. It predates the candidate.
  Process kills cover only process loss.
- [ ] <!-- acceptance:cryptography --> Qualify the [post-quantum migration checks](PROJECT_ISOLATION.md#post-quantum-migration-checks)
  on the candidate. Verify hybrid TLS and downgrade refusal on direct, Harbor
  and management paths. Exercise certificate and key rotation, encrypted
  volume enforcement and backup recovery. Record ML-DSA interoperability,
  issuer and release-signing support, remaining classical dependencies,
  handshake cost, wake latency and peak RAM. Require independent review
  of the evidence before making any post-quantum claim.
- [ ] <!-- acceptance:distribution --> Complete accessibility, signed distribution, dependency and security
  review. Track unresolved defects and performance regressions by severity.

## 1.0.0-rc.1 — candidate acceptance

- [x] <!-- acceptance:upgrade --> Rehearse the documented installation and upgrade from released artifacts
  on clean supported systems. Repeat end-to-end and recovery checks against
  those binaries. Publish provenance, compatibility matrix and remaining risks.
- [ ] <!-- acceptance:production --> Require no unresolved data-loss, isolation, misleading-success or
  release-blocking defects. Require evidence for every supported production
  workflow including both profiles. Hold the candidate if evidence is missing.

Targeted tests accompany each change. Run broader suites at release boundaries.
Keep exploratory probes, generated examples and synthetic data out of the
production user journey. Release commits and tags come from reviewed main.

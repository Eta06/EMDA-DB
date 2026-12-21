# Open release risks after 0.9

Use this register with the [release plan](RELEASE_PLAN.md). Severity
describes the consequence of shipping a claim without evidence. A gap
in qualification does not establish that data was lost.

## Blockers for a production candidate

| Scope | Missing evidence | Requirement to close |
| --- | --- | --- |
| Durable writes on each advertised storage stack | [Process loss](DURABILITY_OBSERVER.md) leaves the kernel and device running. | Run the [paired power-loss drill](DURABILITY_OBSERVER.md#paired-pi-power-loss-evidence) on authorized disposable hardware with the observer on independent storage. Record device, firmware, filesystem, mount options, write-cache policy, recovery outcome and every ACK. Preserve failed images for review. |
| Cryptography | [Hybrid key exchange](PROJECT_ISOLATION.md#post-quantum-migration-checks) protects session establishment. Certificate chains, optional RS256 federation and release signing have separate trust dependencies. | Publish per-hop test results and signer inventory, review rotation and encrypted restore drills, and qualify each advertised security profile against the shipped binaries. |
| Public compatibility | [RC1 baseline](../benchmarks/results/2026-12-21-rc1-review/#contracts) covers the reviewed interfaces and formats. | Reopen review on changes and repeat affected checks on replacement binaries. |
| Distribution | Linux 0.8 archives carry checksums. Both [0.9.0 assets](../benchmarks/results/2026-12-13-09-shipped) passed independent provenance checks. The default Lens build uses ad hoc signing. The RC1 distribution ZIP has a stapled Developer ID ticket. The [replacement ZIP](../benchmarks/results/2026-12-21-rc1-review/#signed-mac-downloads) passed the Intel and Apple silicon virtual graphics checks. Interactive testing remains open. | Repeat both verification and identity rejection checks for each release. Before distributing a downloaded Mac app, qualify Developer ID signing, notarization and launch on a clean machine. |
| Isolation and recovery | Process-local ownership tests cannot establish remote fencing. Automated dependency checks do not cover access-control logic. | Review authorization, tenant boundaries, recovery ownership and secret handling on the exact candidate. Keep any unqualified providers out of the support matrix. |

Any confirmed loss of an acknowledged mutation, cross-project disclosure,
silent corruption, or success reported for an uncommitted operation stops
promotion. Retain a minimal reproducer, the failing revision, the fix and
a repeat on the release artifact. Resolve ambiguous writes by reading state
before making another change.

## High impact

- **Single-key PUT follow-up · SDK owner.** The [small PUT control](../benchmarks/results/2026-12-14-python-put-control/)
  recorded an unknown TLS reply in one incomplete launch. The operation
  and cause remain unknown. The replacement run passed on fresh storage.
  Ordinary 1 KiB p99 was higher in five of six completed macOS pairs.
  The [Linux ARM64 repeat](../benchmarks/results/2026-12-14-linux-point-put/)
  saw no unknown replies. The paired median increase was 3 µs in the
  three-session control, with an 8 µs median absolute gap between identical
  SDKs. Repeat on the signed candidate and preserve failed stores.
  Do not infer an ACK or retry a write on error.

- **Separate server budget.** [Sixteen Linux trials](../benchmarks/results/2026-12-14-isolated-atomic/)
  completed without OOM with an independent 64 MiB server limit and 128 MiB
  client limit. Server peaks reached 64.41 MiB during writes. Account for
  this when sizing hosts. Background replay cut calls above 50 ms from 98
  to three across 25,600 calls per arm but improved p99 in only three of
  eight pairs. Keep it opt-in.
- **Economy lock queue.** [Four-writer Linux measurements](../benchmarks/results/2026-12-14-deadline-queue/)
  found a lower p99 with a single deadline wait at 128 MiB with independent
  clients, but lower throughput at 64 MiB with threaded clients. Keep
  the existing poll interval. Repeat at equal memory and client topology.
- **Economy atomic write p99.** In [paired Linux TLS trials](../benchmarks/results/2026-12-14-paired-tls/)
  with 16 × 4 KiB inserts, median p99 rose 27.4% and 13.0% against
  c4ade235. The crossed test did not isolate a consistent regression
  to either component. [V3 sync timing](../benchmarks/results/2026-12-14-atomic-sync/)
  found a separate maximum above 100 ms by median in both versions at
  the first delta publication. [Replay trials](../benchmarks/results/2026-12-14-delta-publish/)
  reduced the median publication wait for ordered 64-byte inserts from
  27 to 17 ms. The 4 KiB stall remains. At 64 MiB shared memory the
  4 KiB p99 rose 17.3% across four pairs with substantial variation
  outside publication. In the [same-binary control](../benchmarks/results/2026-12-14-replay-control/),
  reversing launch order reversed the p99 shift even before the changed
  code ran. Publication took a median 171 ms with 4 KiB values, including
  a replay walk with a median of 153 ms. [Reusing value CRCs](../benchmarks/results/2026-12-14-replay-crc/)
  reduced paired replay time by 6.45% while request p99 rose 4.66%
  and throughput fell 2.70%. [Earlier publication](../benchmarks/results/2026-12-14-publication-target/)
  reduced the maximum in all 24 pairs but raised p99 in 22. Keep
  the current threshold. The [32 MiB follow-up](../benchmarks/results/2026-12-14-publication-cadence/)
  reduced maximum latency in all 12 pairs but increased the second
  slowest request in all 12, including repeated overwrites.
  [Concurrent reads during replay](../benchmarks/results/2026-12-14-replay-readers/)
  took a median 0.39 ms versus 145.42 ms when aligned with replay start.
  [Reads issued at file staging](../benchmarks/results/2026-12-14-stage-readers/)
  took a median 0.59 ms versus 12.07 ms. Neither test covers contention
  during manifest replacement. The triggering writer and queued writers still wait.
  An [overlap prototype](../benchmarks/results/2026-12-14-overlap/)
  reduced maxima in 24/24 pairs but used more memory on inserts, left
  a longer recovery tail and showed mixed p99 results. It remains
  outside the engine. The [bounded slot follow-up](../benchmarks/results/2026-12-14-overlap-slots/)
  reduced peak insert RSS versus the first prototype in 6/6 pairs. Both
  workloads retained a higher peak than synchronous publication. All 36
  process kills recovered exact final values. The [four-writer follow-up](../benchmarks/results/2026-12-14-overlap-multi/)
  cut requests above 50 ms from 228 to five in 51,200 calls per arm.
  All 32 restarts passed after file-cache eviction. Injected tmpfs ENOSPC
  and quota refusals preserved acknowledged writes. Overwrite p99 rose
  3.66% by median pair. These results describe the archived prototype.

  The bounded implementation is available for diagnostics with
  `EMDA_PROBE_DELTA_REPLAY=1` at economy worker startup. The default
  remains synchronous. An append crossing 56 MiB requests one speculative
  replay. The worker checks disk space and quota before replay and again
  before publication. It charges up to 16,384 slots and 4 MiB of retained
  key payload plus reference counts against the maintenance budget.
  It discards stale work and [checks for pause or shutdown](../benchmarks/results/2026-12-14-replay-stop/)
  after capture, during speculative replay and before final publication.
  A check follows 256 visited operations or 1 MiB of visited value bytes,
  whichever comes first. Shutdown still joins the worker and may wait for
  a whole record or batch, blocked I/O, a gate or final publication.
  A missing cached prefix skips speculative work. A verified base-only
  open and a successful fold now retain the running digest. A newer run published during a fold
  keeps its own verified boundary. The foreground path checks a rebuilt
  hash against the last trusted digest before extending it. This prevents
  a fold from adopting post-open log damage through a newly computed
  first-run digest. It cannot retroactively detect damage already included
  in an older folded checkpoint's digest. A [synthetic reproducer](../tests/fixtures/fold-damage-v09/)
  succeeded on 0.9.0 and failed closed during fold on `de992a87`. Run the candidate's
  [offline record check](SELF_HOSTED_SERVER.md#offline-plain-log-verification)
  before upgrading plain stores. Compare historical data with
  independent records when investigating suspected damage.
  The existing hard-limit path still verifies and publishes under the
  writer gate. In the [integrated Linux trial](../benchmarks/results/2026-12-14-integrated-replay/)
  requests above 50 ms fell from 243 to 32 per 51,200 calls. The worst
  overwrite still took 1,001 ms with replay enabled. [Submission bounds](../benchmarks/results/2026-12-14-replay-timing/)
  place it before the first replay. It did not recur under instrumentation.
  Peak server RSS increased slightly and the recovery tail grew. Keep replay opt-in
  pending time-correlated I/O measurements, sustained mixed loads,
  repeated folds and quota pressure with independent writers.
  Repeat p99 and maximum checks on the pinned build
  and controlled host load before claiming a tail latency improvement.

- **Memory and service availability.** In [mixed trials](../benchmarks/results/2026-12-12-mixed-soak)
  an ordinary worker using tmpfs exhausted 64 MiB. A disk-backed workload
  has a different memory budget. Qualify the documented disk, concurrency
  and admission limits over longer runs. Include refused operations in
  availability results. During [the 15-minute trial](../benchmarks/results/2026-12-12-08-qualification)
  the economy worker returned 5,850 busy replies across reads and writes.
  The [hour-long 0.8.0 trial](../benchmarks/results/2026-12-12-08-shipped/endurance)
  recorded 11,812 busy replies and 120 reclaims. The [0.9.0 repeat](../benchmarks/results/2026-12-13-09-shipped/endurance)
  recorded 12,399 busy replies with 120 reclaims. Both trials used small live sets.
  In a [short paired trial](../benchmarks/results/2026-12-13-reclaim-wait)
  a 250 ms reclaim wait cut busy replies from 519 to 9, but the longest
  successful request rose from 35 to 79 ms. Qualify longer reclaims and
  connection saturation before considering a default change.
  A [timed overlap probe](../benchmarks/results/2026-12-13-reclaim-resume)
  found all 28 remaining busy replies on SQL with a 250 ms wait in the
  quieter run. [Queue counters](../benchmarks/results/2026-12-13-economy-admission)
  attributed all ten Linux SQL refusals in two follow-up runs to the 50 ms
  statement wait. A 250 ms admission budget avoided these refusals but
  increased the longest successful request from 65 to 80 ms. Keep this
  opt-in. In a [32-connection burst test](../benchmarks/results/2026-12-13-queue-bursts)
  the longer budget still left 720 of 960 writes refused at full width.
  Limiting callers to four concurrent writes avoided refusals with the
  longer budget. A [one-hour mixed run](../benchmarks/results/2026-12-13-admission-endurance)
  with both waits at 250 ms recorded six economy busy replies across 120
  reclaims. One successful KV delete took 1.02 seconds. Investigate tail
  latency under matched load and repeat with larger stores on Linux.
  In [eight Linux arm64 trials](../benchmarks/results/2026-12-14-wide-admission/)
  with wide atomic probes, setting both waits to 250 ms reduced busy
  replies from 526 to three. Median completions/s fell 3.6%. In two
  follow-up economy runs the longest successful calls fell outside the
  observed reclaim intervals. Investigate stalls outside maintenance too.
  The [hour-long wide probe run](../benchmarks/results/2026-12-14-wide-soak/)
  recorded a 1.840 s ordinary KV update and a 1.835 s economy SQL update.
  A [short follow-up with a separate sync probe](../benchmarks/results/2026-12-14-sync-tail/)
  found 144 of 148 slow economy calls overlapped reclaim by at least
  10 ms. No worker request reached 250 ms. The longer stalls remain
  unexplained. Recheck on the pinned build.
  Periodically resuming grouped reads after a scattered prefix improved mixed medians but showed
  long Linux stalls. The experimental patch remains outside the engine.
- **SQL point reads.** The [Linux 64 MiB trials](../benchmarks/results/2026-12-13-sql-linux)
  found lower CPU cost for two alternating queries in 39 of 40 pairs.
  Single-query median throughput fell 6.87% with default scheduling and
  2.10% with CPU affinity. A [later run with a same-binary control](../benchmarks/results/2026-12-13-sql-response/linux)
  did not consistently reproduce that slowdown. Three-query throughput
  changed by −6.31% with default placement and +6.35% with affinity.
  The [second-chance policy](../benchmarks/results/2026-12-13-sql-admission)
  reduced CPU for three queries in the single-reader series. Two-query throughput
  varied with run order and pinned p99 rose 1.85% overall.
  With [four macOS readers](../benchmarks/results/2026-12-13-sql-scope-load)
  rotating three queries, median server CPU per request rose 2.36% on
  ordinary and 0.58% on economy. [Linux with four readers](../benchmarks/results/2026-12-13-sql-scope-load/linux)
  found 2.24% higher ordinary CPU for three projections on pinned CPUs.
  Pinned mixed economy throughput fell 4.21% and p99 rose 9.80%,
  while default placement reversed both trends. [Counting successful reuse](../benchmarks/results/2026-12-13-sql-scope-load/success/linux)
  reduced pinned mixed economy CPU 2.58% with nearly flat throughput.
  Ordinary mixed throughput fell 0.86% pinned and 1.60% by default.
  [Private filtered plans](../benchmarks/results/2026-12-13-sql-scope-load/filtered/linux)
  reduced mixed economy CPU 4.57% pinned and 5.42% by default. Ordinary
  mixed throughput fell 2.07% pinned with a 6.47% higher worst-reader
  p99, but rose 4.58% by default. Repeat on a dedicated host.
  [Syntax miss counts](../benchmarks/results/2026-12-13-sql-scope-load/success/probe)
  show more parsing under concurrent rotation than FIFO. Test alternative
  policies with unrelated KV traffic before changing eviction behavior.
  [Borrowing catalog bytes](../benchmarks/results/2026-12-13-sql-catalog)
  changed single-reader economy throughput by less than 0.3% across
  three query schedules on macOS. The trial patch was set aside.
- **Read speed and cost.** The [million-key embedded comparison](../benchmarks/results/2026-12-12-embedded-reads)
  found slower repeated reads for default economy than SQLite at 64 MiB.
  In a [separate TLS comparison](../benchmarks/results/2026-12-13-point-frame/),
  economy 64-byte GET p99 rose 11.2% across builds after the soak.
  Alternating encoders within a process did not reproduce the increase.
  [Interleaving two fresh builds with pinned virtual CPUs](../benchmarks/results/2026-12-13-point-frame/#linux-64-byte-whole-build-comparison-with-cpu-affinity)
  gave median paired p99 changes of −2.74% for economy and +1.21% for
  ordinary. The earlier increase remains unexplained. Recheck both
  profiles on isolated hardware with the candidate.
  A [continuing random stream](../benchmarks/results/2026-12-13-residency)
  also trailed SQLite. Kernel random advice reduced bytes but showed
  inconsistent throughput across three paired cycles.
  [Page grouping with a separate point reader](../benchmarks/results/2026-12-13-page-groups)
  cut read volume on an inline fixture. It required a larger directory,
  an extra file descriptor and more disk than compacted SQLite. Its
  throughput still trailed that control.
  [Short separators](../benchmarks/results/2026-12-13-point-separators)
  reduced the opt-in directory capacity by 38% on that key distribution.
  Investigate macOS write stalls over one second and retest full scans
  before considering this mode as a default.
  [Radix routing](../benchmarks/results/2026-12-13-block-radix) improved
  median throughput by 7.08% on 64 hot keys and 0.46% on the wider
  default layout in warm macOS trials. Check skewed and mixed-prefix
  workloads. In the [64 MiB Linux repeat with distinct values](../benchmarks/results/2026-12-13-unique-stream)
  compacted SQLite led both economy layouts in all six rounds. The
  opt-in reader halved continuing read bytes relative to SQLite but
  read 27.5% more across open and both passes. Measure costs over the
  expected worker lifetime before changing defaults.
  [Scattered checkpoint bulk reads](../benchmarks/results/2026-12-13-bulk-read)
  improved in all 12 pairs at 64 MiB. With [repeated log offsets](../benchmarks/results/2026-12-13-bulk-hints)
  the narrower Linux hint change doubled median continuing slot throughput
  for four copies per key at 64 MiB. Two-copy latency varied and the
  extended two-copy run read 6.7% more bytes. In separate
  [concurrent trials](../benchmarks/results/2026-12-13-bulk-concurrency),
  shortening the state lock reduced writer p99 by 34–36% at 64 MiB while
  median single GET latency increased 5–12%. Check sustained contention
  and server workloads before generalizing.
  With [four point readers and one writer](../benchmarks/results/2026-12-13-point-concurrency),
  dropping the guard before payload reads cut elapsed time 12% at 64 MiB.
  At 256 MiB writer p99 increased 5.3%. In [TLS trials](../benchmarks/results/2026-12-13-tls-point-concurrency)
  with four readers at 64 MiB, writer p99 fell 19–21% but the median
  maximum GET rose in both series. At 256 MiB writer p99 increased
  0.4–4.5%. Investigate outliers and retest under sustained load. The
  original and changed builds each exceeded the configured 64 MiB peak
  once by 8 KiB and 4 KiB respectively. Neither qualifies a hard bound.
  A [separate index guard](../benchmarks/results/2026-12-13-base-read-guard)
  increased Linux PUT and GET p99 by 15% and 9% at 64 MiB despite
  improving warm macOS tails. It was excluded from the engine.
  [Worker policy trials](../benchmarks/results/2026-12-13-tls-memory-high)
  found no peak violations with the 60 MiB threshold enabled. Two trials
  without it exceeded 64 MiB. At one CPU, a shorter quota period reduced
  maxima but worsened GET p99 in all four pairs. Keep the current settings
  and repeat with sustained multi-tenant traffic through ingress.
  The [wide mixed workload](../benchmarks/results/2026-12-12-kv-wide)
  measured a single timed round. Repeat with pinned builds, equal
  durability, matched data and client resource accounting before making
  speed or cost claims. Measure tail latency alongside throughput.
  The [alpha trial with equal total resource ceilings](../benchmarks/results/2026-12-12-kv-equal)
  trailed SQLite with one client and PostgreSQL with eight. A later
  [warm payload comparison](../benchmarks/results/2026-12-12-payload)
  showed improvements on repeated reads. It did not retest mixed writes.
  The [inline layout study](../benchmarks/results/2026-12-12-economy-read-layout)
  found lower process RSS in one configuration but higher total I/O and
  slower startup-inclusive reads than SQLite. [Reserve reuse](../benchmarks/results/2026-12-13-reserve-open)
  reduced open I/O but slowed the buffered workload, so it remains
  limited to the Linux direct verification experiment.
  The [non-inline block comparison](../benchmarks/results/2026-12-13-economy-blocks)
  found faster random reads on a warm Mac with 4 KiB blocks. At 64 MiB
  on Linux the same block setting slowed repeated reads in all four rounds
  with the default cache. The smaller cache reduced RSS but missed the
  throughput and tail latency targets.
- **Accessibility.** Run the [Harbor checks](../apps/harbor/README.md)
  and [Lens checks](../apps/lens/README.md) on packaged builds. The Harbor
  tests on local Chrome completed without inconclusive contrast results
  after the alpha. Repeat on packaged builds. Validate spoken state changes, keyboard
  focus, reduced motion and confirmation flows with assistive technology.
  Treat an inaccessible destructive-action warning as a blocker.

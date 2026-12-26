# Changelog

Notable changes are recorded here. See [the versioning policy](docs/VERSIONING.md) for release and compatibility rules.

## [Unreleased]

### Changed

- Economy reads update the order of verified checkpoint blocks in place.
  This reduces allocations when readers revisit several cached blocks.
  The cache byte limit and integrity checks are unchanged.

- [Harbor Web comparisons](apps/harbor/README.md#compare-two-snapshots)
  show both filenames, capture times and exact byte counts. A warning
  identifies snapshots imported out of time order. Differences always
  subtract the previous import from the current one.

### Fixed

- Online checkpoint compaction now reports the replacement log size at
  handoff. Writes that start after handoff and finish before the call
  returns no longer inflate `OnlineCompactionReport::compacted_log_bytes`.

## [1.0.0-rc.1] - 2026-12-20

### Added

- Optional `--luks2-volume-uuid UUID` for offline economy rebuilds on Linux.
  The [restore drill](docs/LUKS2_DRILL.md) checks refusal on a mismatched volume.

- [Offline log verification](docs/SELF_HOSTED_SERVER.md#offline-plain-log-verification)
  for stopped plain V2 and V3 stores before upgrade, including superseded
  records and individual operations inside atomic batches.

- Opt-in [economy background log verification](docs/RELEASE_RISKS.md)
  for diagnostics with `EMDA_PROBE_DELTA_REPLAY=1`. The existing
  synchronous publication path remains the default.

- Management gateways can check both client and intermediate revocation
  with [two DER lists](docs/CRL_OPERATIONS.md#management-clients-with-an-intermediate)
  via `client_issuer_crl` alongside `client_crl`. Older gateways reject the
  new field.

- [Atomic KV writes](docs/SELF_HOSTED_SERVER.md#writing-kv-pairs-atomically)
  for up to 64 distinct keys on unsharded ordinary and economy projects
  in Rust, Python and Node. `CheckpointStore::write_batch_detailed_until`
  bounds submission time and reports uncertain outcomes after submission.

- [Batched KV reads](docs/SELF_HOSTED_SERVER.md#reading-known-kv-keys-together)
  for unsharded ordinary and economy projects in Rust, Python and Node.
  Each call reads up to 64 keys from one state with a 127 KiB value budget.
  `Store::get_many_bounded` and `CheckpointStore::get_many_bounded` enforce
  a caller-supplied value byte cap.

- Optional [economy reclaim wait](deploy/harbor/README.md#waiting-for-reclaim)
  (`economy_reclaim_wait_ms`, 0–500 ms, default 0) queues up to eight data
  requests during an active reclaim within the request deadline. Remove the
  option before downgrading to 0.9.0.

- Harbor [on-demand routing](deploy/harbor/README.md#on-demand-routing)
  accepts `check_server_crl` to check worker leaf revocation at readiness.
  Python clients and readiness probes can enable `check_server_crl_chain`
  to cover intermediate revocation too. Each readiness attempt reloads
  the configured PEM bundle.

- Rust [`Client::with_server_crl`](docs/SELF_HOSTED_SERVER.md#rust-server-certificate-revocation)
  and Harbor [`worker_crl`](deploy/harbor/README.md#worker-certificate-revocation)
  optionally check the server leaf against a DER revocation list.
  For intermediate revocation, Rust adds `Client::with_ca_pem_and_server_chain_crls`
  and Harbor adds `worker_issuer_crl`.
  Older binaries reject unknown route fields. All shards must use the
  same policy and a live replacement cannot weaken it.

- Node `Client` accepts [`serverCrl`](sdk/node/README.md#checking-server-certificate-revocation)
  for server revocation checks on requests and sessions.

- Python `Client` accepts `check_server_crl=True` for server leaf
  revocation checks using an [operator-maintained PEM bundle](sdk/python/README.md#checking-the-server-certificate-against-a-revocation-list).

- Node `PartitionedProject.sqlReadAll` accepts an optional `concurrency` of
  1–4. The default stays sequential. See the [loopback results](benchmarks/results/2026-12-13-node-fanout).

### Changed

- EMDA-DB and its Node.js and Python clients now ship under the
  [EMDA-DB License 1.0](LICENSE), including the No Claude exclusion in
  Section 10. Earlier revisions and third-party licenses are unchanged.

### Fixed

- Economy delta publication now retains the SHA-256 state verified at
  base-only open and after folding. Previously, a change to already
  verified log bytes before the first delta could be incorporated into
  the new digest and survive a fold. A missing cached state now requires
  a match against the selected base or newest run before extending it.
  An active handle can still publish from a cached digest without seeing
  later disk damage. A fold or reopen rechecks the covered bytes.

- Enforce [PEM trust bundle dates](docs/SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
  on load and new handshakes for Rust clients, Harbor workers reached
  through ingress and management client authentication. Renew before the
  earliest expiry, including unused overlap roots. Rust callers can combine
  this with leaf revocation via `Client::with_ca_pem_and_server_crl`.

- Harbor checks project KV, document, administrative and scoped SQL
  grants before contacting a worker. Align ingress and worker grants
  before upgrading. A narrower ingress policy can reject requests even
  if the worker allows them. Workers still authorize every operation
  and remain responsible for applying SQL row predicates.

- Harbor rejects late worker readiness and local service confirmations.
  A route that finishes draining after its deadline no longer starts a
  transfer. The relay rechecks the time remaining after socket selection
  and reads before forwarding data.

- A request waiting for a project to wake can only join that exact opening.
  A replacement or expired 100 ms wait returns `busy`. The request deadline
  includes acquiring the project state lock and takes precedence over the
  shared wake budget.

- Economy `economy_reclaim` enforces its original request deadline across
  closing admission and draining active requests. Expiring before closing
  admission returns `timeout`; expiring while draining restores admission
  and returns `busy` without staging a new generation.

- Node single requests no longer send after a failed or expired TLS handshake.
  A synchronous socket write failure reports an unknown outcome without retry.

- Harbor Web keeps keyboard focus inside the reclaim dialog during blocking
  runs, declines file drops while a project sheet is open, preserves contrast
  and focus indicators under forced colors and 200% text scaling, and serves
  bundled license notices at `/assets/LICENSES.txt` in live mode.

### Changed

- Committed economy reads and snapshots stay available while delta runs stage
  and replay. Harbor worker TLS relays enable `TCP_NODELAY`.

- Python `kv_put_many` avoids intermediate hex strings for common large
  batches. [Frame CPU measurements](benchmarks/results/2026-12-14-python-hex/)
  cover Linux and macOS.

- Ordinary and economy KV PUT and compare-and-put reuse the hexadecimal
  request buffer, saving [one temporary allocation](benchmarks/results/2026-12-13-put-buffer/)
  for nonempty values. The wire format and commit rules are unchanged.

- The server encodes single-key KV reads directly into the response frame.
  [Loopback tests](benchmarks/results/2026-12-13-point-frame/README.md)
  measured lower server CPU per 4 KiB and 64 KiB read on macOS arm64.

- Checkpoint point reads, including size-limited server reads, let
  writers append during log payload I/O. See the [mixed workload results](benchmarks/results/2026-12-13-point-concurrency).

- `CheckpointStore::get_many` releases its state read lock once all keys
  are resolved. Writers can append while the batch reads committed log
  values. See the [concurrent trials](benchmarks/results/2026-12-13-bulk-concurrency).

- Linux `CheckpointStore::get_many` issues bounded read-ahead hints
  for slow, scattered log reads. See the [bulk read trials](benchmarks/results/2026-12-13-bulk-read).

- SQL replies reuse column names and text cells during JSON construction.
  See [range and point read measurements](benchmarks/results/2026-12-13-sql-response).

- Reuse two short `sql_read` statements within the existing 512-byte text
  budget. Economy projects can retain two plans for one table generation.
  Give both entries a second chance when a third query arrives.
  See [alternating queries](benchmarks/results/2026-12-13-sql-alternating)
  and [rotating queries](benchmarks/results/2026-12-13-sql-admission).
  Allocate the shared statement only after cache admission.
  Denied requests and SQL execution errors no longer count as cache reuse.
  See [concurrent reads](benchmarks/results/2026-12-13-sql-scope-load).
- [Row-filtered SELECTs](benchmarks/results/2026-12-13-sql-scope-load/filtered)
  reuse the table definition checked in the same transaction and no longer
  retain single-use plans containing row-filter values.

- Reduced checkpoint directory memory for [fixed-width blocks](benchmarks/results/2026-12-13-fixed-stride).
  Readers derive the stride at open without rewriting existing files.
- Added [economy queue diagnostics](deploy/harbor/README.md#economy-admission)
  to admin status and an optional `economy_admission_wait_ms` for SQL-enabled
  projects. The default stays at 50 ms. Remove the option before a downgrade.
- Reduced checkpoint block directory memory and added experimental
  [economy point reads](deploy/harbor/README.md#experimental-point-reads).
  This per-project option trades more directory memory and potential scan
  overhead for fewer disk reads on small random lookups. Existing projects
  keep their read policy. Remove the setting before downgrading to 0.9.0.

## [0.9.0] - 2026-12-13

Experimental release for macOS and Linux. Review the [upgrade requirements](https://github.com/Eta06/EMDA-DB/blob/v0.9.0/docs/COMPATIBILITY.md#upgrade-from-080)
and [open production risks](https://github.com/Eta06/EMDA-DB/blob/v0.9.0/docs/RELEASE_RISKS.md)
before deployment. Back up data and verify recovery before upgrading.

### Added

- Linux x86_64 archives and checksum files carry signed build provenance.
  Follow the [verification instructions](https://github.com/Eta06/EMDA-DB/blob/v0.9.0/docs/LINUX_RELEASE.md#verify-and-install)
  before extracting the server.
- The [durability observer](https://github.com/Eta06/EMDA-DB/blob/v0.9.0/docs/DURABILITY_OBSERVER.md)
  records requests and acknowledgements on an independent client.
  Release checks now exercise older readers, restore of 0.8.0 archives,
  rollback and repeated writer crashes on disposable upgraded stores.
- Data and Harbor ingress listeners can [rotate TLS certificate pairs](https://github.com/Eta06/EMDA-DB/blob/v0.9.0/docs/SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
  on SIGHUP independently of credential policy. Workers using systemd
  credential copies still need a restart to pick up changed source files.
- The management TLS gateway accepts an optional [client certificate
  revocation list](https://github.com/Eta06/EMDA-DB/blob/v0.9.0/docs/SELF_HOSTED_SERVER.md#management-client-certificate-revocation)
  from a dedicated issuer. SIGHUP reloads the gateway certificate, key,
  client CA and configured list together for new connections.

### Changed

- Fixed KV shards reject `packed_sql` during configuration validation.
  Previous servers could accept the combination even though shards
  refuse SQL requests. Remove the unused packed configuration before
  upgrading a fixed KV shard.
- The Linux direct verification experiment reuses verified checkpoint
  totals for reclaim reservations when no delta runs are present.
  Buffered verification retains the existing index pass.
- Lens keeps the active connection when another profile is removed,
  preserves Command-Delete for text editing and announces confirmed
  mutations to VoiceOver.
- Checkpoint reads retain smaller directories. Economy SQL can reuse
  one verified table and SELECT plan per open project. Python and server
  KV framing avoid redundant copies on common requests.
- Inline point sessions use verified checkpoint values when available.
  Such reads skip the log copy and cannot detect damage to that copy.
  Full log verification remains available. Inline storage stays opt-in.

### Fixed

- Both server profiles check KV response size before loading a large
  log value. Conditional writes stream the current value through checksum
  and digest verification to bound temporary memory use.
- Harbor keeps keyboard focus during import, maintenance and error recovery
  and improves contrast for action buttons and instructions.

### Limitations

- The protocol and disk formats remain compatible with 0.8.0. TLS
  certificates, keys and management client CA bundles must be regular
  files. Use the documented restart
  procedure to refresh systemd credential copies.
- Physical power loss on the current build, long-term endurance, independent
  security review and notarized Lens distribution remain open. Performance
  varies by workload and memory pressure.

## [0.9.0-alpha.1] - 2026-12-12

Experimental qualification build. Use disposable data or verified backups.
The [risk register](https://github.com/Eta06/EMDA-DB/blob/v0.9.0-alpha.1/docs/RELEASE_RISKS.md)
lists open production gates. See the [Linux verification instructions](https://github.com/Eta06/EMDA-DB/blob/v0.9.0-alpha.1/docs/LINUX_RELEASE.md#verify-and-install)
before unpacking the server archive.

### Added

- The Linux release workflow now requests signed build provenance for
  both the archive and checksum list. Publication requires verification
  against the release workflow, tag and exact source commit.

- A disposable KV durability observer records requests and acknowledgements
  to an independent local journal. It checks the recovered state without
  retrying uncertain writes. It does not control power or fault injection.

### Changed

- Point sessions on checkpoint views, snapshots and transactions now use
  verified inline values after read admission. A hit skips reading the
  log copy and therefore cannot detect damage to that copy. Full log
  verification remains available. Inline storage stays opt-in.

- Check ten Rust feature combinations with the minimum supported compiler.
  Benchmark runs can select a pinned server runtime for newer glibc.
  Matched comparisons reject inconsistent runtime metadata.

### Fixed

- Preserve Harbor keyboard focus during import, maintenance and error
  recovery. Improve enabled and hover contrast on action buttons.
- Close oracle test sessions before unrelated requests. A long maintenance
  phase could leave the following SQL check using an expired connection.
- The delta kill test now handles an interrupted batch only after checking
  the exact pending bytes and the witnessed boundary. Server startup
  continues to reject incomplete records until explicitly repaired.

### Limitations

- No automatic storage migration. The 0.8 protocol and disk formats are
  unchanged. Signing covers the Linux archive and checksum file only.
- Physical power loss, long-term endurance, independent security review
  and notarized macOS distribution remain open. No general performance
  advantage over other engines has been established.

## [0.8.0] - 2026-12-12

### Security

- Require serde_json 1.0.157 or later in the engine and fuzz harness.
  See [RUSTSEC-2026-0649](https://rustsec.org/advisories/RUSTSEC-2026-0649.html),
  [0650](https://rustsec.org/advisories/RUSTSEC-2026-0650.html) and
  [0659](https://rustsec.org/advisories/RUSTSEC-2026-0659.html).
- Update the bundled SQLite reference used by tests and benchmarks for
  [RUSTSEC-2026-0459](https://rustsec.org/advisories/RUSTSEC-2026-0459.html).
  Development builds with SQLite now require Rust 1.89. Library and
  server builds retain the Rust 1.85 minimum.

### Added

- Ordinary projects can configure `max_live_key_bytes_per_store` for the
  data and SQL stores. Both default to 8 MiB. Recovery also enforces this
  cap, including historical live sets. KV redistribution JSON accepts
  `max_live_key_bytes_per_shard` with the same default and range.
  Rust callers constructing `ReshardOptions` literals must add
  `max_live_key_bytes_per_shard: 8 << 20` to retain prior behavior.
- Economy projects can lower the verified checkpoint block cache with
  `economy_block_cache_bytes`. Zero disables it. The default remains 8 MiB.
- Single-log encrypted restore accepts `--new-witness v2` to start a
  fresh plaintext log identity on a protected destination volume.
  This enables recovery of a Linux V3 economy backup on macOS.
- Linux economy reclaim can prefetch scattered small values in a bounded
  queue. The copy still verifies values in key order.

### Changed

- Economy point reads verify the entire delta block without allocating a
  key per entry. Full checkpoint maintenance uses a reusable buffer and
  leaves the point cache available for queries. Inline checkpoints validate
  value lengths before allocation and account for payloads in block planning.
- Rust callers matching every variant of `remote::Operation` must handle
  `KvComparePut` and `KvCompareDelete` when upgrading from 0.7.0.
- Lens requires conditional KV edits. Python and Node clients can create
  keys if absent and replace or delete values if their bytes still match.
  Conditional edits require both read and write permission. A scoped
  `write_only` grant still allows ordinary puts and deletes.
  Upgrade workers and Harbor ingress first. Confirmations never retry writes automatically.
- Exact checkpoint block boundaries skip redundant directory probes.
  Ordered checkpoint, recovered view, store and snapshot scans reuse verified
  inline base values when available. As with point reads, a later change to
  the log copy requires a separate audit or reopen to detect. Inline writes
  remain off by default.

### Fixed

- Ordinary document reads avoid full index snapshots. Larger ordinary
  projects can use the shared snapshot budget up to 65,536 keys and 16 MiB
  of encoded keys. Requests over those limits can still fail.
- Simple SQL sorts avoid repeated copies of identical ordering targets.
  Workers and ingress reject oversized SQL parameter arrays before decoding
  an entire operation. More than 256 parameters return `limit`. Nested
  parameters return `invalid_request`. These checks can precede authentication.
- Python and Node check acknowledgements for ordinary KV and document
  mutations and retire malformed sessions without retrying writes.
- Harbor blocks maintenance on stale snapshots and checks wake and reclaim
  replies before recording completion. Lens keeps actions tied to the
  original lookup, flags SQL results from previous inputs and distinguishes
  unconfirmed collection creation from a refusal.
- Graceful shutdown joins the idle monitor before closing economy stores.
  This fixes a race where the server could exit while an idle close was
  still waiting for a maintenance worker.
- Harbor ingress holds each project's in-flight slot until the TLS reply
  finishes or fails, including replies to failed forwards. Idle sessions
  release their project slot before waiting for another frame.
- Python validates KV replies with bounded hex conversion. Python and
  Node close the session on malformed KV values. Rust, Python and Node
  sessions retire on `invalid_request` and `unsupported_version` to avoid
  sending later writes on a connection the peer may have closed.
- Lens supports keyboard navigation out of multiline editors and marks
  uncertain SQL writes for read-only verification. Harbor includes notices
  for the JavaScript packages actually bundled with the application.

### Limitations

- This experimental release does not establish a performance lead.
  See the [mixed KV comparison](https://github.com/Eta06/EMDA-DB/tree/v0.8.0/benchmarks/results/2026-12-12-kv-wide)
  for latency, CPU, storage and memory costs. The default economy profile
  still trails SQLite on the 64 MiB embedded base read test.
- The [mixed service trial](https://github.com/Eta06/EMDA-DB/tree/v0.8.0/benchmarks/results/2026-12-12-mixed-soak)
  covers five minutes per profile on ext4. Economy returned busy during
  maintenance. The ordinary worker exhausted 64 MiB with data on tmpfs.
  A killed process or a lost connection can leave write outcomes unknown.
  Inspect state before retrying.
- Process termination and restart tests do not qualify physical power
  failure. Lens requires a local build, Python and compatible TLS libraries.
  Its local signature does not provide Developer ID signing or notarization.

## [0.7.0] - 2026-12-12

Experimental release. Upgrade the server and SDKs together. Back up and
test recovery before enabling economy SQL. Older workers do not support
the new operations. Keep a pre-upgrade backup for rollback.

### Added

- Harbor Web can connect to a single project through a local operator
  process. Inspect status and usage, wake storage and confirm a grant-zero
  reclaim with a local audit log. Offline snapshot comparison remains available.
- Lens can browse keys and create, edit or delete text values with explicit
  confirmation. Writes are unconditional. Re-read after an uncertain result.
- Opt in to SQL on economy projects with `economy_sql`. Tables, indexes
  and the catalog use a dedicated namespace within the shared quota.
  Document transactions now reserve the additional prefix
  `\0emda-sql-rows\x01`. Embedded callers must check existing raw keys
  for collisions before using the isolated SQL constructor.

- Browse keys by prefix on unsharded ordinary and economy projects with
  `kv_keys`. Each page requires read access across the whole prefix. Pages
  have exclusive cursors and do not share a snapshot. Rust applications
  matching every `remote::Operation` variant must handle `KvKeys` and
  `ProjectWake`, plus `ProjectPing` for credential checks without data access.
- Project administrators can inspect the configured idle interval through
  `project_status` and use `project_wake` to open storage without a data query.

- Lens now supports document CRUD and parameterized SQL. Review the full
  statement and parameters before sending a write.
- Harbor ingress accepts sequential requests per TLS session, authorizing
  and routing each request independently.

### Changed

- Bound waits for economy SQL and document admission and concurrent opens.
  Clients must still handle busy responses.
- Reclaim sizes the compacted log from verified index entries. The copy
  still checks values before publication.

### Limitations

- Economy SQL is opt-in and uses smaller limits than ordinary SQL. A
  single statement runs per economy project. Online index DDL and DROP
  TABLE are unavailable over TLS. See [SQL coverage](https://github.com/Eta06/EMDA-DB/blob/v0.7.0/docs/SQL_ORACLE.md).
- Reclaim can block a project for minutes on a disordered log. See the
  [scan experiment](https://github.com/Eta06/EMDA-DB/tree/v0.7.0/benchmarks/results/2026-12-12-scan-locality)
  and [mixed workload](https://github.com/Eta06/EMDA-DB/tree/v0.7.0/benchmarks/results/2026-12-12-economy-sql-64m).
- Harbor live mode requires the local operator. Lens is built from source,
  requires Python 3.15 and is signed locally without notarization.
- The [KV comparison](https://github.com/Eta06/EMDA-DB/tree/v0.7.0/benchmarks/results/2026-12-12-kv-mixed)
  is a small diagnostic. Production performance and power-loss qualification remain open.

## [0.6.1] - 2026-12-12

The 0.6.0 publishing job was stopped before release. This patch includes
the planned 0.6 features and the following recovery fix.

### Fixed

- Economy reclaim verifies the generation identity before retiring a
  sibling. A directory created by another process during preparation stays
  intact. A partially removed generation remains inside the owned stage.
  Run maintenance only in a private, exclusively managed project directory.
  If an earlier build was interrupted with an unidentified sibling, keep
  all files for operator review. Recovery refuses to guess its ownership.

### Added

- A Linux x86_64 server archive with package metadata, third-party licenses
  and SHA-256 checksums. The release workflow runs the packaged executable
  through TLS, concurrent wake, reclaim and restart checks.
- An offline `rebuild-economy-data` command to reconstruct the managed
  checkpoint after restoring a single-store encrypted archive. Keep the
  original backup and run this on a fresh, stopped restore only.

- Opt-in economy document operations with `economy_documents`. Collections
  share the KV quota and reclaim cycle. Existing economy projects remain
  KV-only unless their configuration enables documents.
- Lens for macOS with saved connection profiles, read-only KV inspection
  over TLS, and system, light and dark appearances. The relocatable macOS
  app bundles the bridge, SDK and Finder icon. It needs a compatible
  Python 3.15 installation and uses an ad-hoc signature for local testing.
- Harbor Web for offline project usage snapshots with local JSON import,
  a sortable HeroUI project table, responsive detail panel, light and dark
  themes, illustrated project types, quota breakdowns, worker metrics and
  a Python export command. Import two bundles for the same project to
  compare storage and peak worker memory.

### Changed

- Overlap scattered small value reads on Linux during large public
  checkpoint-store scans while preserving ordered, checksum-verified results.
  The economy scan benchmark now compares complete key/value pages on SQLite
  and EMDA and records a digest of the returned stream.

- Store 16–22 byte live keys directly in the in-memory index on the
  normal path, retaining the short-key comparison and existing disk format.

### Fixed

- Re-arm idle shutdown after successful economy reclaim and after a
  drain timeout. A concurrent idle check could leave the project open.
  The [64 MiB recheck](https://github.com/Eta06/EMDA-DB/tree/v0.6.1/benchmarks/results/2026-12-12-economy-documents-recheck)
  verified idle close, wake and two restarts without a data mismatch.

- The default economy reclaim reserve now counts only the last mutation
  of each key in a batch. It retains inline values that a pending checkpoint
  can still need. The data log still grows on updates and deletes.
- Harbor reports economy quota usage using the shared data limit, excluding
  the ordinary data and SQL log limits.

### Limitations

- Economy projects support KV and optional documents. SQL and encrypted
  on-disk project stores still require the normal profile. Read the
  [upgrade and restore procedure](https://github.com/Eta06/EMDA-DB/blob/v0.6.1/docs/UPGRADE_DRILL.md)
  before upgrading. Use a single-store backup for economy projects.
- The [Linux document and KV test](https://github.com/Eta06/EMDA-DB/tree/v0.6.1/benchmarks/results/2026-12-12-economy-documents-64m)
  observed explicit `busy` replies during simultaneous wake. Use bounded
  backoff for this response. Check the state before retrying an ambiguous write.
- The [Linux scan comparison](https://github.com/Eta06/EMDA-DB/tree/v0.6.1/benchmarks/results/2026-12-12-kv-scan-and-contention)
  still shows a gap to SQLite. Results apply to the workloads shown.

## [0.5.0] - 2026-12-04

### Added

- An experimental economy profile for checkpoint stores, for servers with
  64 MiB per worker. Recent changes go to on-disk delta runs. A background
  worker merges and folds them into the base, and one byte quota covers all
  of the store's files. Durable independent writes share group commits.
  Operators can reclaim the log into a compacted generation, with a reserve
  kept in the quota for that.
- Economy KV data in the TLS server, for Harbor free-tier projects. It comes
  with a 64 MiB systemd worker unit, an admin reclaim request, and index
  cache and worker I/O diagnostics in usage reports. [Harbor acceptance](https://github.com/Eta06/EMDA-DB/blob/v0.5.0/benchmarks/results/2026-12-03-economy-kv-harbor-atlas-64m/harbor-acceptance.log)
- Economy stores read base checkpoints in the `EMDAIDX2` format as well as
  `EMDAIDX1`. Stores written by earlier main builds with inline values on
  keep opening.

### Changed

- Skip delta run block reads for absent keys with in-memory key filters.
  Full record verification with random keys dropped from 77-82 s to 44 s at
  1M keys in 64 MiB. [Measurement](https://github.com/Eta06/EMDA-DB/blob/v0.5.0/benchmarks/results/2026-12-03-economy-vs-sqlite-atlas-64m/bloom-run.md)

### Fixed

- Admit a delta run before hashing the log prefix, so that a refused
  publication does not hash the whole prefix again.
- Keep the verified-block cache limit across a delta reclaim.
- Stop and join the economy maintenance worker at server shutdown.
- Refresh the usage directory identity after an economy reclaim.

### Limitations

- The economy profile is experimental and trails SQLite in 64 MiB (Atlas, 1M
  keys, SQLite WAL with `synchronous=FULL`):
  - EMDA leads full record verification with random keys: 44 s against
    171-180 s.
  - SQLite leads point reads after writes: ~300 us against 17-24 us p50.
  - SQLite leads single-writer durable writes: about 1,000-1,240/s against
    2,000-2,480/s.
  - SQLite leads RSS: 12-18 MiB against 6.4-9.8 MiB.
  - Ordered full scans run at about 3,000 keys/s.
  [Comparison](https://github.com/Eta06/EMDA-DB/blob/v0.5.0/benchmarks/results/2026-12-03-economy-vs-sqlite-atlas-64m/bloom-run.md) · [Read diagnosis](https://github.com/Eta06/EMDA-DB/blob/v0.5.0/benchmarks/results/2026-12-03-economy-vs-sqlite-atlas-64m/read-diagnosis.md)
- These experimental diagnostics are not supported features and are not
  measured gains:
  - the inline value writer (`economy_inline_values`, off by default);
  - the Linux open-time verification probes `EMDA_PROBE_VERIFY_NOREUSE` and
    `EMDA_PROBE_VERIFY_DIRECT`.
  With 64-byte values in 32 KiB blocks, inline values were a net loss in
  64 MiB. NOREUSE had no measurable effect. O_DIRECT reopened about 20%
  faster with the same reads. [Inline](https://github.com/Eta06/EMDA-DB/blob/v0.5.0/benchmarks/results/2026-12-03-economy-vs-sqlite-atlas-64m/inline-ab.md) · [NOREUSE](https://github.com/Eta06/EMDA-DB/blob/v0.5.0/benchmarks/results/2026-12-03-economy-vs-sqlite-atlas-64m/noreuse-ab.md) · [O_DIRECT](https://github.com/Eta06/EMDA-DB/blob/v0.5.0/benchmarks/results/2026-12-03-economy-vs-sqlite-atlas-64m/direct-ab.md)
- The experimental Linux `Store::open_preallocated` mode still cannot
  recover every interrupted boundary. A commit boundary that reached disk
  before its log can make the open refuse the store, even when the
  previously acknowledged prefix is intact.

## [0.4.1] - 2026-11-30

### Added

- An experimental Linux `Store::open_preallocated` mode with a per-open log
  capacity ceiling and independent synchronized commit boundary.
- Reusable authenticated hybrid TLS sessions for standalone KV operations.
  Rust, Node.js and Python clients can send sequential requests over one
  connection.

### Changed

- Store short live-index keys inline and use smaller value locations for
  Store and checkpoint overlays. Rebuild unrestricted indexes with a single
  ordered lookup for each short-key put. [Index measurements](https://github.com/Eta06/EMDA-DB/blob/v0.4.1/benchmarks/results/2026-11-30-kv-packed-current/README.md) · [Reopen measurements](https://github.com/Eta06/EMDA-DB/blob/v0.4.1/benchmarks/results/2026-11-30-kv-reopen-phases/README.md)
- Collect small concurrent Linux mutations into fewer sync rounds and wake
  preallocated-store writers individually under contention. [Matched KV benchmark](https://github.com/Eta06/EMDA-DB/blob/v0.4.1/benchmarks/results/2026-11-30-kv-current-refresh-mixed/README.md)
- Reuse encoded child offsets for atomic batch publication and validate batch
  children directly during log recovery. [Pi 5 batch benchmark](https://github.com/Eta06/EMDA-DB/blob/v0.4.1/benchmarks/results/2026-11-30-kv-batch-engine-pi/README.md)
- Use timed point records for standalone KV writes and avoid copying the full
  index for point requests. [TLS service benchmarks](https://github.com/Eta06/EMDA-DB/blob/v0.4.1/benchmarks/results/2026-11-30-kv-tls-point-record/README.md)
- Decode only required columns for eligible packed SQL aggregates.

### Fixed

- Release the SQL projection publication lock on every exit, including
  publication failures while another process holds an inherited descriptor.

### Limitations

- SQLite led the paired durable single-key write medians at three and sixteen
  clients on Pi 5. EMDA led all paired completion windows in the same matrix.
  [Embedded and loopback KV comparison](https://github.com/Eta06/EMDA-DB/blob/v0.4.1/benchmarks/results/2026-11-30-kv-current-refresh-mixed/README.md)
- At 32,768,000 keys per case, embedded EMDA reached 820,018 keys/s and
  led completion against embedded SQLite and LMDB and loopback Redis.
  SQLite led batch write median and used the least peak RAM. All 12 cases
  verified 393,216,000 pairs after reopening or restart. [Large-scale benchmark](https://github.com/Eta06/EMDA-DB/blob/v0.4.1/benchmarks/results/2026-11-30-kv-ryzen-32m/README.md)

## [0.3.1] - 2026-11-29

### Fixed

- Apply SQL primary-key upper bounds to storage range observations so
  independent updates beyond the bound can commit concurrently.
- Strengthen the packed file publication test by explicitly releasing an
  advisory lock and checking the specific injected filesystem errors.

In the matched Linux fixture with four writers and twelve readers, the
range fix reduced definite write conflicts from 359 to zero. Each build
acknowledged 512 write batches, and every value matched after reopening.
[Reproduction and results](https://github.com/Eta06/EMDA-DB/blob/v0.3.1/benchmarks/results/2026-11-29-sql-range-admission/README.md)

## [0.3.0] - 2026-11-29

First tagged source version of the experimental EMDA-DB engine for macOS
and Linux. Rust 1.85 remains the minimum supported toolchain.

### Added

- Ordered key-value operations, indexed JSON documents, and a bounded SQL
  dialect over the same durable transaction engine.
- An opt-in standalone server with authenticated hybrid TLS, scoped API
  keys, per-project resource limits and configurable idle closure.
  Rust, Node.js and Python clients are included in the source tree.
- Authenticated encrypted backups, verified restores, replicated project
  log streams, operator-managed failover and recovery tooling.
- Opt-in authenticated packed projections for eligible numeric SQL tables.
  Background refresh rebuilds from a witnessed snapshot while writes continue
  and verifies later commits before the file can serve queries.
- Report the running executable's package version with `emda-server --version`.

### Changed

- Decode numeric SQL scans into typed slots, limit retained hash-join columns,
  and merge packed updates while sharing unchanged rows.
- Keep the package versions for the engine and bundled Python and Node.js
  clients aligned at 0.3.0. Protocol and disk formats use separate version
  numbers.
- Verify the TLS server, packed SQL and encrypted backup suites before
  publishing a matching GitHub tag as a source release.

### Limitations

- The engine and operational tooling are experimental. The SQL dialect is
  bounded, and the service uses the EMDA protocol. Review the versioned
  storage and migration guarantees before upgrading existing data.
- Packed SQL requires an eligible table and explicit configuration. The
  canonical log remains the recovery source. Linux process interruption
  checks passed on either side of file replacement. Physical power-loss
  testing of that publication path remains open.
- The release provides source archives. Package registries and Windows
  validation are outside this release.

See the [release README](https://github.com/Eta06/EMDA-DB/blob/v0.3.0/README.md),
[compatibility policy](https://github.com/Eta06/EMDA-DB/blob/v0.3.0/docs/VERSIONING.md)
and [roadmap evidence](https://github.com/Eta06/EMDA-DB/blob/v0.3.0/docs/ROADMAP_PROGRESS.md).

## Development history before 0.3.0

These entries record earlier development milestones. Limitations in this
section describe their original revisions.

- Decode four-field SQL scan rows directly and store the log generation
  once per checkpoint range observation.
- Decode analytical SQL rows into typed column slots. Reuse scan buffers
  and reduce grouping, join and checkpoint observation overhead.
- Store only the columns SQL joins need in bounded arena chunks to reduce
  allocation churn and macOS peak resident memory.
- Reuse schema-guided row decoding for SQL join scans.
- Provision the empty systemd credential mount point before concurrent project
  starts to avoid a bind-mount creation race.
- Encode ordered integer SQL primary keys eight hex digits at a time.
- Validate text slices during schema-guided SQL scans to avoid a separate
  whole-row UTF-8 pass.
- Verify replication input digests during archive copy to save a read pass.
- Add an opt-in delay after durable replication pages to reduce frequent small transfers.
- Run up to four Python SQL partition reads concurrently with shared request limits.
- Enable TCP_NODELAY for Python SDK connections to reduce short-request latency.
- Route trusted Harbor connections on demand and suspend idle workers.
- Add encrypted standalone checkpoints with witnessed suffix recovery.

- Add opt-in authenticated encryption for ordinary live store logs and commit
  witnesses, plus native encrypted restore under a separate destination key.

- Add opt-in SQL row-filtered mutations and operator provisioning of
  federated management grants.
- Add authenticated AES-256-GCM full-log backups and restore.
- Add an operator-controlled sleep, wake and move command for dedicated
  Harbor EC2 workers with an encrypted gp3 volume.

- Add Node.js and Python clients for KV, document and SQL operations over
  hybrid TLS. Exercise both clients against the Rust server in CI.
- Accept signed federated management access tokens on the mTLS key gateway.
- Authorize direct SQL joins against every input table and allow a text
  equality row policy for scoped standalone reads.
- Allow Linux projects to require the configured LUKS2 volume at startup
  and on cold wake.

- Add an opt-in remote key management listener with mandatory client
  certificates, account tokens, hybrid TLS 1.3 and connection admission.
  Add operator provisioning, rotation and revocation for management accounts.

- Add a host-local delegated key authority with separate management
  accounts and project grants, plus optional automatic policy detection.

- Add local operator commands to issue, list, rotate and revoke scoped API
  keys in the durable self-hosted policy.

- Add per-project request rate limits, administrator resource status and
  verified physical storage ceilings on dedicated Linux project volumes.

- Allow self-hosted operators to replace the API key policy with `SIGHUP`.
  Validate and publish all project grants atomically, and keep the current
  policy when validation fails.

- Add a Rust remote client with hybrid TLS and scoped self-hosted API keys.
  A scoped key is limited to its allowed KV prefixes and document
  collections, single SQL tables and its configured role.

- Support opt-in idle closure of a self-hosted project's two stores. An
  authenticated and authorized request can reopen them under a shared wake
  limit. Store handles remain open for active requests, and reopening a
  damaged store fails closed. Add a Linux systemd deployment for separate
  project service accounts and CPU, memory and task caps.

- Add the feature-gated self-hosted TLS server for SQL, documents and key-value
  requests. It has project-scoped credentials and roles, separate project
  stores, request and connection admission, log quotas, and hybrid TLS 1.3 key
  establishment by default. See [server configuration](docs/SELF_HOSTED_SERVER.md).

- Add SQL derived tables `FROM (SELECT ...) AS name` and non-recursive
  `WITH` CTEs. The source query, any supported `SELECT` or join, runs in
  the statement's transaction and its rows (at most `max_select_rows`)
  feed an outer `WHERE`, select list or aggregates with `GROUP BY` and
  `HAVING`, `ORDER BY`, `OFFSET` and `LIMIT`. Ten queries match SQLite on
  both backends.
- Add SQL `FULL [OUTER] JOIN` as the only join of a statement: the left
  join followed by the right table's unmatched rows, with `WHERE`, `ORDER
  BY`, `OFFSET` and `LIMIT` applied to the union within `max_select_rows`.
  Six queries match SQLite on both backends.
- Add aggregates over SQL joins: `COUNT`, `SUM`, `AVG`, `MIN` and `MAX`
  (including `COUNT(DISTINCT ...)`), `GROUP BY` over columns of any joined
  table, `HAVING`, and `ORDER BY`/`LIMIT` over the groups, with the same
  result rules as single-table aggregates. The join runs unchanged and
  feeds at most `max_sort_rows` rows into at most `max_groups` groups.
  `EXPLAIN` adds an `aggregate` step. Nine queries over inner, left and
  right joins match SQLite on both backends.
- Accept SQL `RIGHT [OUTER] JOIN` as the first join of a join statement. It
  runs as the mirrored `LEFT JOIN`, keeping the written column order for
  `*`, and matches SQLite on the tested queries, alone and followed by
  further joins. Later `RIGHT` joins and `FULL` joins remain unsupported.
- Add `ON DELETE CASCADE` and `ON DELETE SET NULL` to SQL foreign keys.
  A parent `DELETE` deletes or clears child rows in the same transaction,
  recursively and at most 16 levels deep, within `max_mutation_rows` and
  `max_visited_rows`; any `NO ACTION` or `RESTRICT` reference left behind
  still fails and undoes the statement. `SET NULL` checks the child's
  `CHECK` constraints and is refused on `NOT NULL` columns. Tests cover both
  backends, multi-level and self-referencing cascades, bounds, and 600
  random statements compared with SQLite.
- Add SQL `CHECK` constraints, column- and table-level, over the table's
  own columns without parameters or subqueries. `INSERT` and `UPDATE` fail
  with a constraint error when a check is `FALSE`; `NULL` passes. Checks are
  bound at `CREATE TABLE`, kept in the catalog, and limited to 32 per table
  of 4,096 bytes each. Tests cover both backends, transactions, reopen,
  invalid checks, and random writes compared with SQLite.
- Add literal column `DEFAULT` values to SQL `CREATE TABLE`. They are
  checked against the column type, length and `NOT NULL` when the table is
  created and fill omitted columns on `INSERT`; explicit values, including
  `NULL`, win. Expressions, `DEFAULT` on primary keys, `DEFAULT VALUES` and
  `ADD COLUMN ... DEFAULT` are rejected as unsupported. Tests cover both
  backends, reopen, indexing of defaulted values and a SQLite comparison.
- Add bounded, uncorrelated subqueries (`expr [NOT] IN (SELECT one_column ...)`,
  `[NOT] EXISTS (SELECT ...)`, and scalar `(SELECT one_column ...)`) to the
  embedded SQL subset:
  - Supported in `WHERE` (`SELECT`, `UPDATE`, `DELETE`), `HAVING`, `SELECT`
    lists (including `ORDER BY` aliases), `UPDATE ... SET`, and
    `INSERT ... VALUES`, with either single-table `SELECT` or `INNER`/`LEFT`
    `JOIN` subquery bodies.
  - Preserves SQL three-valued logic (including `x IN (empty)` = `FALSE`,
    `x NOT IN (empty)` = `TRUE`, and `NOT IN` over sets containing `NULL` never
    yielding `TRUE`), exact `INTEGER`/`REAL` comparisons, `NULL` on empty scalar
    subqueries, and `SqlError::Constraint` when a scalar subquery returns more
    than one row.
  - Rejects correlated references to outer tables/columns with
    `SqlError::Unsupported`, enforces parser nesting limit
    `MAX_SQL_SUBQUERY_DEPTH` (`4`), shares `SqlLimits::max_visited_rows` across
    inner and outer scans, adds `SqlLimits::max_subquery_values` (default
    `32,768`, hard max `131,072`) for `IN` materialization without truncation,
    runs inside the statement's `ReadSet` `DocumentTransaction` (raising
    `SqlError::Conflict` on concurrent inner-table mutations), preserves outer
    PK/index access paths alongside subqueries, optimizes `pk IN (subquery)`
    point lookups when small, and emits `subquery` steps in `EXPLAIN`.
- Add single-column `FOREIGN KEY` constraints (`REFERENCES parent [(col)]` and
  `FOREIGN KEY (col) REFERENCES parent [(col)]`) to the embedded SQL subset:
  - Targets must be the parent's `PRIMARY KEY` or a column backed by a `Ready`
    single-column `UNIQUE` index with a matching base type.
  - Supports `NO ACTION` / `RESTRICT` (default, enforced at statement end
    inside the statement's `ReadSet` transaction so staged writes, forward
    references in multi-row `INSERT`, and self-references work and concurrent
    conflicting writes surface as `SqlError::Conflict`).
  - Child-side parent delete/update checks use the child's primary key or a
    safe `Ready` child index when available, and otherwise run a bounded scan
    enforcing `SqlLimits::max_visited_rows`.
  - Refuses `DROP TABLE` on referenced parent tables (while allowing
    self-referencing tables and detaching parents when a child table is
    dropped) and refuses `DROP INDEX` on the last `Ready` single-column
    `UNIQUE` index backing a foreign key; existing stored catalogs without
    foreign-key metadata remain backward-compatible.
  - Composite foreign keys, `CASCADE` / `SET NULL` / `SET DEFAULT`, `MATCH`,
    `DEFERRABLE`, `CONSTRAINT` names, and `ALTER TABLE ... ADD COLUMN ...
    REFERENCES` remain `SqlError::Unsupported`.
- Add `Store::discard_incomplete_tail`, an explicit repair for a log that ends
  inside a record whose append was cut short, which `Store::open` refuses. It
  removes only such a record at or after the witnessed commit boundary, so no
  acknowledged write is lost.
- Reduce checkpoint-backed point/indexed read latency and full-scan overhead
  without weakening verification, isolation, or durability guarantees:
  - Store packed first-key prefixes up to 256 bytes per checkpoint block in
    `CheckpointView` (bounded by `CheckpointViewLimits`, falling back to full
    verified-block comparison for longer shared prefixes), eliminating
    intermediate binary-search block reads for document/SQL keys that share
    the 16-byte reserved document prefix.
  - Enable `CheckpointStore`'s verified-block LRU cache by default with
    `DEFAULT_CHECKPOINT_BLOCK_CACHE_BYTES` (8 MiB, clamped to
    `CheckpointViewLimits::max_file_bytes`, allocated lazily as blocks are
    SHA-256-verified; configurable down to `0` via
    `set_checkpoint_block_cache_limit`; standalone `CheckpointView` and
    `RecoveredCheckpointView` remain uncached by default). Serialize limit
    updates with store state transitions, recheck the authoritative limit under
    the cache lock on insert, and preserve the configured limit (while clearing
    retired caches) across `compact_and_replace`, rollover, and online handoff.
  - Batch index-entry to document fetches within a scoped transaction/snapshot
    point-read session, reusing the loaded verified checkpoint block, state/read-set
    guards, and bounded log read-ahead across rows in an index page.
  - Add bounded 64 KiB ephemeral log read-ahead (within a 4 KiB gap) for scans,
    `get_many`, and batched point reads on both `Store` and checkpoint-backed
    views, preserving per-value CRC-32 verification and admission boundaries.
  - Avoid provably redundant tree-bound traversals when decoding stored
    documents whose encoded JSON length mathematically guarantees the node and
    depth limits, while continuing to enforce every `CollectionSchema` rule.

- Reduce macOS V2 (`EMDALOG2`) durable commit latency without changing the
  on-disk format or weakening durability guarantees: on local macOS APFS and
  HFS+ volumes (`fstatfs` `MNT_LOCAL`) reporting `VOL_CAP_INT_BARRIERFSYNC` via
  `fgetattrlist` where `records.log` and `commit.state` share the same device
  (`st_dev`), synchronize `records.log` with `fcntl(F_BARRIERFSYNC)` (retrying
  `EINTR`, falling back strictly to `F_FULLFSYNC` on
  `ENOTSUP`/`EOPNOTSUPP`/`EINVAL`/`ENOTTY`, and propagating all other errors
  such as `EIO` without updating `commit.state`) followed by mandatory strict
  `fcntl(F_FULLFSYNC)` on `commit.state` (retrying `EINTR` only, never silently
  degrading to plain `fsync(2)`). Unwitnessed legacy logs, cross-device V2
  stores, and other volumes retain full syncs. Enabling V3 (`EMDALOG3`) on
  macOS was considered and deferred because Apple does not explicitly document
  APFS xattr persistence under `F_FULLFSYNC` across power loss and APFS
  profiling showed nearly identical latency to V2 barrier-ordered sync; macOS
  continues creating V2 stores and rejecting V3 opens as unsupported.

- Advance the experimental Rust package version to `0.2.0`.

- Add `begin_rotation`, `RetainedRotationJob::prepare` and
  `complete_rotation` to managed and authorized retained catalogs. The
  successor is prepared off the writer path while writes continue, then
  completed with a brief catch-up of later writes, under a catalog quota
  reservation.

- Let independent writing `Store` transactions share a group-commit sync.
  They take shared barrier access and validate against both the published
  index and every queued but unpublished write. A transaction overlapping a
  pending write waits for it to publish, then conflicts. Exclusive writers
  still wait for every pending transaction.

- Add `DocumentTransaction::request_usage` and
  `DocumentSnapshot::request_usage`, which report admitted read units and
  bytes and staged write units and bytes in the units of the request
  limits.

- Add `CheckpointStore::set_checkpoint_block_cache_limit` and
  `checkpoint_memory_status`. The opt-in, byte-limited cache serves
  verified checkpoint blocks without rereading or rehashing them. The
  status reports the block directory, overlay and cache memory. The cache
  is off by default.

- Add `CheckpointStore::open_managed_deferring_prefix_verification`,
  `verify_covered_prefix` and `covered_prefix_verified`. The opt-in open
  reads the checkpoint and suffix without hashing the covered log history,
  so recovery cost no longer grows with that history. Live values are still
  checked on read, and a bounded later verification restores the full check.
  Default opens are unchanged.

- Let ordinary writers proceed while `Store::compare_exchange` or
  `increment_i64` waits for its sync, and let a blind `write_batch` without
  live-key limits use shared access. Atomics and other exclusive writers
  still wait for the acknowledgement.

- Add `OnlineCheckpointStore::set_disk_budget_detailed` and
  `reconcile_disk_budget_detailed`. Each returns a `PublicationFailure`
  separating a refusal before the budget record changes from an uncertain
  install, limit change, removal or reconciliation.

- Add `OnlineCheckpointStore::set_retired_snapshot_log_limit` and
  `retired_snapshot_log_bytes`, matching `OnlineStore`. A per-handle limit
  on retired log history that owned snapshots still pin. A handoff that
  would exceed it returns `WouldBlock`, before any work when the current
  generation is already pinned. Releasing the last view of a generation
  releases its charge.

- Add `lookup_many` and `lookup_many_planned` to `DocumentDatabase`,
  `DocumentTransaction` and `DocumentSnapshot`. They return every foreign
  document whose entry in a named non-unique index carries the source
  row's complete typed tuple, in foreign ID order. `LookupManyLimits`
  requires per-source, total and response-byte limits. Exceeding any of
  them fails the whole lookup. The one-to-one lookups are unchanged.

- Allow automatic checkpoints on a disk-budgeted managed store. Enabling
  and each rollover are admitted before they remove or write anything,
  including the exact checkpoint, staging markers, the selection
  replacement and the triggering append. A refusal returns `StorageFull`
  with the store unchanged. Under a budget, pinned slots are never reused,
  and a deselected external checkpoint stays charged while a snapshot reads
  it. Appends are now charged just before they are written, after any
  suffix refusal. A budgeted open also removes abandoned stages from the
  store directory. `DiskBudgetStatus` reports `automatic_reserved`. Older
  versions refuse to open a budgeted store with automatic checkpoints.

- Add `update_matching` and `delete_matching` to `DocumentDatabase` and
  `DocumentTransaction`. Each applies update operators to, or deletes,
  every document matching a `DocumentFilter` in one transaction and
  returns the count. `MatchOptions` requires `max_scanned` (up to 1,024)
  and `max_matched` (up to 128). Exceeding a limit, invalid update input
  (even with no matches) or any per-document failure commits nothing. The
  default selection scans the whole collection. `MatchOptions::planned`
  uses index probes and trusts index maintenance.

- Add `DocumentFilter::EndsWith` for case-sensitive UTF-8 string suffix
  filters, with the same 256-byte operand cap and string-only semantics as
  `StartsWith`. A suffix alone does not select an index.

- Validate a managed checkpoint store's disk-budget record, and its
  compatibility with automatic checkpoints, before the open adopts a
  pending tail or cleans automatic stages. A damaged or incompatible record
  is now refused with the witness unchanged instead of after adoption.

- Fail closed when a managed checkpoint disk-budget record publication is
  uncertain. A directory sync error after the record rename no longer
  leaves an installed budget detached or an old, larger limit in force.
  Writes and maintenance are refused until the store is reopened.

- Add `OnlineCheckpointStore::set_maintenance_source_read_limit`, a
  per-handle ceiling on the logical source reads of each online checkpoint
  handoff, including scheduled ones. Every source read of the handoff is
  admitted before it happens, including the final comparison and the
  final source confirmation.

- Admit online checkpoint compaction's initial source-log pass against
  its read ceiling before reading the prefix or reserving disk-budget
  space. Previously an under-budget attempt verified the whole prefix, and
  on a budgeted store reserved space, before refusing.

- Add `OnlineCheckpointStore::cleanup_retired_staging_with_scan_limit`.
  It bounds the verification that finishes an interrupted retirement by
  the same combined checkpoint and log scan as a bounded recovery open. It
  is admitted from the pinned checkpoint descriptor and the
  witness-verified log length, and refuses before any removal.

- Add opt-in `query_planned_estimated` and `explain_query_estimated` for
  documents. They choose among eligible range-class index paths by bounded
  index-entry counts, under total entry and scan-call budgets that charge
  every seek, and report the estimate work. Estimate reads join the
  transaction's read set and read limits. Default planning is unchanged.

- Add an opt-in scheduled reclamation worker for `OnlineCheckpointStore`.
  It runs the online handoff on an interval or on request, with size and
  growth thresholds. Under the maintenance lease it defers while a replaced
  generation is pinned, while disk-budget maintenance is outstanding, or
  when the budget cannot fit the replacement. It stops on a leftover
  previous path or an uncertain handoff. Workers report deferred checks.

- Compare the online checkpoint handoff's source and replacement with an
  ordered streaming walk instead of paired scan pages. Each value pair is
  streamed through two 64 KiB buffers with both checksums verified, so the
  final comparison no longer materializes up to two 32 MiB pages.

- Add a persistent logical disk budget for managed checkpoint-backed stores.
  `OnlineCheckpointStore::set_disk_budget` stores the limit in the store
  directory. Appends and online compaction are admitted before they
  allocate, against live files, a durable replacement reservation, previous
  generations awaiting removal and generations still held by owned
  snapshots. Ordinary opens, managed rebuilds, managed rollovers, automatic
  checkpoints and the blocking handoff refuse budgeted stores.

- Add `OnlineCheckpointStore` for managed checkpoint-backed stores. It
  compacts while callbacks continue, catches up acknowledged writes,
  publishes a verified replacement with its own checkpoint and managed
  selection by atomic exchange, and can then reclaim the previous
  generation. Owned snapshots keep reading a reclaimed generation until
  dropped. Scoped retired cleanup resumes interrupted checkpoint-store
  retirement, including a partly removed automatic checkpoint root.

- Write and synchronize the bounded initial snapshot for online compaction
  before reopening the private candidate for catch-up.

- Synchronize complete private compaction and retained restore copies once
  after writing their bounded groups, before output verification and publication.

- Enable verified blocking compaction, online handoff and retired-log
  reclamation on macOS APFS using atomic directory exchange.

- Add an inclusive combined scan budget for historical and recovered
  read-only checkpoint opens, charging the log range each view verifies.

- Add an inclusive checkpoint and log scan budget for managed and explicit
  writable checkpoint recovery, including pending-tail confirmation.

- Avoid repeated document reads from disjunction ranges wholly contained
  in another range on the same index.

- Plan the source query for document lookups by ID or unique tuple, including
  on captured snapshots. Report the chosen access path and actual source work.

- Reuse the log and witness synchronization from local retained-tail
  adoption when finalizing a recovered authority intent.

- Bound retained recovery and startup retirement under one logical scan
  ceiling, with a separate per-mutation maintenance budget.

- Verify format upgrades in one staged record pass, binding the new header
  and copied record digest. Add independent output-size and scan ceilings.

- Bound full-log backup and restore reads independently of output size.
  Empty legacy restore verifies the exact generated header before installing
  its witness.

- Bound source-log reads for explicit checkpoint creation and rollover with
  opt-in per-call limits and structured publication failures.

- Read and aggregate documents across calls on managed and authority-backed
  retained selections without copying the index or suffix overlay.

- Run bounded counts, sums, and planned integer statistics over captured
  document snapshots, sharing their cumulative read budget.

- Add a per-open logical log read ceiling for automatic checkpoint rollover,
  enforced before checkpoint slot cleanup or the triggering append.

- Add logical read ceilings for retained cutover recovery and archive retirement.

- Add logical read ceilings for retained backup, restore, and authority registration.

- Bound nested JSON equality work across document update conditions and array
  add-unique and remove operators.

- Add a shared per-mutation read budget for automatic retained rotation and
  retirement, with the same ceiling available for cleanup when enabling the
  policy on a recovered handle.

- Add a read budget for explicit retained rotation through successor verification.

- Bound the active-generation verification reads used by retained retirement.

- Add a combined base and suffix scan limit for writable retained recovery.

- Bound the nested values and text bytes examined by document equality and
  membership filters across queries and aggregation.

- Stream large values in checkpoint-backed compaction and verify staged
  values during log replay to reduce temporary memory and avoid value rereads.

- Enforce the checkpoint view's file and block limits before publishing a
  checkpoint-backed compaction handoff candidate.

- Bound source-log reads during online compaction and scoped retired
  cleanup under an optional per-maintenance-call ceiling.

- Add cumulative staging work limits to document transactions, including
  repeated writes to the same key and document index maintenance.

- Bound logical suffix scan bytes on writable retained opens, including
  the confirmation pass required before adopting bytes beyond the witness.

- Report the failed retirement step and observed unlinks when removing
  the ordinary archive of an authority-backed cutover.

- Admit ordinary recovery against a logical scan byte limit that includes
  the additional full-log verification required for pending-tail adoption.

- Report independent authority fence and file removal outcomes for
  authorized retained-generation reclamation.

- Reuse collection metadata when a planned query or aggregation falls back
  to a scan, so it uses the same read budget as the direct scan.

- Compare two fields in bounded document filters and infer their presence
  for eligible indexed queries.

- Use a single lock-protected replacement for file-backed authority
  updates, avoiding directory staging-marker syncs on each retained write.

- Reject an over-budget writable recovery scan before verifying checkpoint
  entries. Admitted opens still verify the full checkpoint and log.

- Stream planned index candidates under their scan budget without rereading
  documents at the public index response byte boundary.

- Reject excess planned query and aggregate candidates before fetching
  their document payloads.

- Allow writable checkpoint recovery to cap logical log scan bytes,
  including the confirming suffix scan required before adopting a pending tail.

- Reuse ordinary transaction read-set ranges for covered pages and point
  reads, reducing duplicate dependencies and commit validation work.

- Exercise writable checkpoint rollover and fresh-process recovery alongside
  retained recovery under the Linux memory ceiling.

- Reject oversized bounded checkpoint rebuilds before the final spill merge,
  using the exact encoded size of the replayed live keys.

- Preserve complete compound index probes and deeper ranges when a required
  range narrows an earlier document membership predicate.

- Add a Linux memory-ceiling check for retained writable recovery. It
  exercises rotation, fresh-process reopen and full state verification,
  and retains the raw benchmark results.

- Bound cumulative source-log reads before a full-log or trusted-base
  managed checkpoint rebuild adopts a tail or publishes a checkpoint.

- Optionally cap cumulative reads of the trusted base checkpoint during
  bounded managed rebuild.

- Store retained sparse-index anchors in one bounded buffer to reduce
  per-block recovery allocations.

- Add cumulative logical read limits across document snapshot pages and
  point reads, including historical checkpoint views.

- Report detailed tail-witness recovery outcomes when opening explicit and
  managed writable checkpoints with optional suffix operation limits.

- Report whether ordinary full-log open failed before, during, or after
  synchronization of an adopted tail's commit witness.

- Add an optional operation budget for ordinary full-log recovery, including
  ordered batch children and operations in an unacknowledged tail.

- Combine logical document read limits and read-set validation limits in
  the detailed transaction API.

- Add an opt-in cumulative validation limit for checkpoint read-set
  transactions across intervening writes.

- Bound live key bytes at the trusted checkpoint and at every suffix state
  during a managed rebuild, with optional count and spill-read caps.

- Plan exact document index probes and prove partial equality guards when
  adjacent integer bounds leave one possible value.

- Reuse checkpoint lookup and output key buffers during bounded managed
  rebuilds.

- Resolve checkpoint suffix membership during the existing trusted index
  verification pass when building a replacement checkpoint.

- Reuse the same distinct batch keys for checkpoint suffix admission and
  automatic rollover. Single-key admission uses no heap scratch space.

- Prepare checkpoint batch value locations during encoding, before append.

- Complete managed checkpoint staging cleanup before adopting a pending tail.

- Reuse relationship lookup key buffers and encode indexed JSON strings
  directly from borrowed values.

- Follow complete scalar tuples through named unique document indexes in
  bounded relationship lookups.

- Preserve retirement headroom across retained catalog rotation and appends
  under a persisted storage quota.

- Explain a planned document query's access path and index probes without
  scanning documents or index entries.

- Add an opt-in cumulative spill-read limit to bounded full-log and
  trusted-checkpoint rebuilds.

- Keep the newest replay chunk in memory during bounded rebuild emission
  when it fits the final merge fan-in.

- Stream the final bounded checkpoint spill merge into checkpoint staging,
  removing the temporary output run and offset sidecar.

- Stream scalar indexed statistics in probe order on success and stop
  querying an index range after a fully consumed short page.

- Add opt-in index-assisted grouped integer statistics with candidate
  bounds, deduplication, and transaction range validation.

- Stabilize managed checkpoint selection and automatic-checkpoint
  configuration before adopting a pending tail when opening a writable
  checkpoint store.

- Report uncertainty from an attempted source-witness update separately
  from checkpoint and selection publication in detailed managed rebuilds.

- Reserve capacity before encoding ordinary blind and transactional batches
  into one DB02 record buffer.

- Keep checkpoint readers available during final read-set validation of
  writing transactions. The writer gate stays held through commit.

- Allow checkpoint reads and snapshots during conditional value checks.
  Other writers remain excluded through commit.

- Compare conditional-write values with fixed scratch buffers and read
  integer counters without temporary heap allocations. Mismatches still
  verify the complete stored value.

- Report retained successor publication and selection attempts separately
  through the detailed compaction methods on managed and authority-backed stores.

- Tighten planned document index ranges with negated comparisons when a
  required positive comparison proves that the same field is indexable.

- Verify checkpoint rollover suffixes with one packed probe array that
  borrows the committed overlay's keys and reserves memory fallibly.

- Optionally protect automatic checkpoint slots pinned by snapshots.
  Rollover defers when all eligible slots are pinned.

- Pack checkpoint lookup landmarks into one bounded array and use
  fallible reservations when building the sparse block directory.

- Verify a checkpoint's covered log once when adopting a complete tail.
  Recovery binds replay and the writer to the same log file.

- Check recovered checkpoint suffix operation and overlay limits before
  hashing the covered log. Successful opens still verify the entire prefix.

- Preserve the live checkpoint view when selection staging fails before
  rename. Detailed rollover and rebuild errors distinguish this from an
  uncertain selection replacement.

- Optionally limit the logical log bytes pinned by retired online snapshots.
  Manual and scheduled handoffs defer before publication if the limit would be exceeded.

- Add bounded integer and UTF-8 string field rules for document schemas.
  Collections using the rules export version 2 archives.

- Add deadlines and idle reaping for owned online snapshots, including
  snapshots that pin an already unlinked generation. The optional online
  reaper follows the live handle across handoffs.

- Share enabled direct and snapshot read admission across online handoffs,
  and release the uncaptured live index when the online handle closes.

- Release the retired live index after online handoff while captured
  snapshots retain their own index roots.

- Capture owned, read-only online-store snapshots that remain readable
  across a synchronized handoff and retired-log reclamation. Snapshot
  reservations share one budget across generations.

- Add per-open mutation ceilings for checkpoint suffix replay and writable
  append admission, counting every child of an atomic batch.

- Add bounded case-sensitive document string-prefix filters. Required
  prefixes can use eligible scalar indexes. Exhaustive Rust matches on
  `DocumentFilter` need a `StartsWith` arm.

- Size disjoint checkpoint spill merges from verified run metadata before
  reading input runs, while retaining full input verification on write.

- Reuse a fixed key buffer for standalone log records during replay and
  retain an owned key only when needed by the recovered index.

- Stream IDs from a single exact document-index probe without retaining a
  second copy for deduplication.

- Share immutable checkpoint suffix keys across snapshot versions and
  rollover verification to reduce repeated allocations.

- Export bounded document collections as versioned JSON and import them
  atomically under a new name, rebuilding declared indexes.

- Compare guarded index-build and schema-migration progress against a token
  retained independently by the caller before advancing either job.

- Reuse checkpoint transaction range observations for point reads inside
  those ranges, including missing keys.

- Reuse a checkpoint transaction's existing range observation for later pages
  within the same bounds. Each page still verifies the checkpoint blocks it reads.

- Optionally limit cumulative document transaction reads by logical operation
  count and bytes. An exceeded limit discards the transaction's staged writes.

- Resume document queries after restart using the same verified historical
  checkpoint and its covered log.

- Query captured ordinary and checkpoint storage snapshots through
  `DocumentSnapshot`. Pages use the captured documents and indexes across
  intervening writes and checkpoint rollover.

- Persist named-index seek positions with a versioned cursor encoding.
  Resumed queries validate the collection, index definition, position and bounds.

- Add detailed inactive-generation retirement outcomes to managed and
  authority-backed retained stores, including for resumed cleanup.

- Report retained-generation retirement sync errors after removing the stage
  payload or its ownership marker. Keep the marker until payload removal is
  durable so a failed sync can be retried.

- Check checkpoint batch quotas and conditional values before encoding.
  Accepted batches use one encoding buffer while readers can use the
  published view.

- Check retained suffix byte and operation limits before encoding a mutation.
  Encode accepted retained batches in one buffer.

- Check that the inactive generation is available and catalog-owned before
  advancing the retained authority revision for reclamation.

- Reject malformed document index markers and unique owners before using
  them in mutations, incremental builds or indexed queries. Check owner
  length before materializing the value.

- Keep committed reads available while manual and automatic checkpoint
  rollover publish and synchronize the managed selection.

- Reject checkpoints whose payload cannot fit the configured block directory
  before reading their index bytes. Streaming checkpoint writers reject
  impossible entry counts before creating a stage.

- Check stored value sizes before reading documents for incremental schema
  migration and index builds, or reading index entries for collection
  verification.

- Enforce the 16 MiB related-document lookup budget before reading a
  target document.

- Add an optional historical live-key ceiling for bounded checkpoint
  rebuilds from a trusted checkpoint and its suffix. Reject an excessive
  checkpoint peak before scanning its index or hashing the covered log.

- Check retained suffix replay limits before copying a candidate base
  during writable import or backup restore.

- Optionally persist the verified authority record before publishing an
  authorized backup restore, so the caller can reconcile it after interruption.

- Restore a bound retained backup directly into a fresh authorized catalog.
  Registration verifies the restored generation before installing its fresh
  authority record. An uncertain directory publication returns the verified
  record for reconciliation.

- Check retained generation entry, key-byte, block and anchor limits
  before copying values during ordinary-store import or cutover.

- Reject infeasible retained-generation index limits before writing a
  successor base. Compaction also checks the actual block layout while
  streaming entries, before copying the value of a disallowed block.

- Group adjacent integers on the last field of a compound membership
  query before rejecting a plan for exceeding the exact-tuple probe cap.

- Narrow indexed membership probes with required mixed-type lists when a
  separate required list already covers every possible match with scalars.

- Add bounded `DocumentFilter::ArrayAllElementsMatch` for relative
  predicates that every object in an array must satisfy. Empty arrays
  match. Downstream exhaustive Rust matches on `DocumentFilter` need a
  new arm.

- Admit detached restore destinations before replay and staging. Reject
  undersized output limits from the base frame when the suffix is empty.

- Reject impossible base limits and mismatched frames before copying the
  body of a retained candidate into a writable generation.

- Stream managed-rebuild verification of the published checkpoint without
  constructing a temporary lookup index.

- Publish ordinary retired-store ownership markers only after they are
  complete and synchronized. Generic staging cleanup can remove abandoned
  marker preparations without touching retired data.

- Synchronize the move of a retired ordinary store before unlinking its
  contents, including on cleanup retry. Persist data-file removal before
  unlinking its lock.

- Retain only projected fields in document query windows after evaluating
  the filter and sort keys on the complete document.

- Bind restore and upgrade witnesses to the verified staged log, reject
  observed staged identity or length changes, and reject nonregular backup
  inputs before opening them.

- Reuse bounded key buffers across entries in spill merges during
  checkpoint rebuild.

- Synchronize the restored store's lock file before publishing its directory,
  and run V2 backup, restore, and upgrade interruption checks on macOS.

- Check document scan limits and empty index marker values before
  materializing storage range entries.

- Check stored document sizes and planned-query byte admission before
  materializing candidate values.

- Enforce the shared planned-query byte limit before decoding the candidate
  that exceeds it.

- Reject an unwitnessed tail before opening the checkpoint for read-only
  recovery, and reject nonregular files on checkpoint open.

- Reject oversized recovery suffixes from the checkpoint header before
  traversing index entries or hashing the covered log.

- Reuse bounded spill buffers during checkpoint rebuild to reduce allocation
  churn in disk-backed replay and merges.

- Optionally share one per-store admission limit across direct key-value
  reads and snapshot reads, including checkpoint-backed bulk reads.

- Reject detached restores that exceed the exact output limits before
  sorting touched keys or creating a staging directory.

- Read grouped restore and compaction values directly into their encoded
  record buffers and check integrity before queuing the record.

- Allow file-backed detached replay and restore to cap distinct suffix keys
  and their bytes independently of the live data.

- Bound retained catalog quota checks to one directory iterator at a time,
  so admitted deep catalogs can reopen within a low descriptor limit.

- Coalesce consecutive runs of integer membership values across compound
  index prefixes into exact probes that skip gaps within the filter range.

- Apply required scalar bounds before admitting compound membership tuples
  and extending membership prefixes.

- Verify synchronized backup descriptors and recheck backup file identities
  before retiring a retained cutover archive.

- Enforce bounded rebuild operation limits before decoding batch children,
  while checking the enclosing record's checksum.

- Reuse encoded keys and the ordered candidate map while intersecting
  repeated document membership predicates.

- Intersect required indexable membership lists on the same field before
  building single-field and compound index probes.

- Verify the retained base after directory synchronization and check that its
  path still names the verified file before tail adoption or returning a store.
  An independently unauthorized suffix fails before the full base scan.

- Reject managed checkpoint selection changes observed by ordinary and
  bounded rebuilds before pending-tail adoption or selection publication.

- Check the destination and existing selection under the source lock before
  ordinary managed rebuild replay and before adopting a pending tail.

- Reject destination conflicts seen by bounded managed checkpoint rebuilds
  before advancing a pending tail's witness.

- Group consecutive integers into exact ranges when a membership list narrows
  an indexed scalar range. Preserve holes and shared candidate limits.

- Narrow planned document ranges to matching membership values on the same
  field, reducing candidate visits while preserving typed bounds and
  transaction conflict checks.

- Keep committed reads available during checkpoint preparation for automatic
  rollover, including the optional background worker. Selection publication
  still excludes readers, and any triggering write follows the durable handoff.

- Keep the committed checkpoint view readable while manual checkpoint copies
  and rollovers prepare and verify the next checkpoint. Mutations still wait
  and the final manual rollover handoff remains exclusive.

- Compare ordinary checkpoint readback directly with the live index, avoiding
  a duplicate map while preserving entry, digest, and witness verification.

- Avoid hashing checkpoint entries twice during streaming publication. The
  complete staged checkpoint and bound source log still pass verification.

- Retry interrupted EOF checks when reading a file-backed retained authority record.

- Assemble the first checkpoint transaction page for a range from the
  same verified locations recorded for conflict detection.

- Merge bounded checkpoint spill files in groups spanning similar numbers
  of replay chunks, reducing repeated rewrites of large runs.

- Reuse a verified checkpoint block within point, range, and bulk reads.
  Each operation starts with an empty buffer and verifies any block it reads.

- Let checkpoint-backed reads use the published view during append and
  synchronization. Writers and full-log operations stay serialized, and a
  complete batch becomes visible only after successful sync.

- Validate read-only transactions against the published index on Store and
  use a shared state lock on CheckpointStore. Write transactions retain
  exclusive commit locking.

- Reuse the verified prefix hash during bounded suffix rebuild, eliminating
  one full log read while preserving verification before witness advancement.

- Publish retained retirement markers only after the complete marker is
  synchronized. Automatic recovery clears abandoned marker preparation
  files left before publication.

- Add independent input and output checkpoint limits to bounded managed
  suffix rebuild. Verify the staged checkpoint before advancing a witness
  for an unacknowledged tail.

- Add a caller-selected backup file size limit to both writable stores. The
  limit includes the full-log backup envelope and is checked before staging.

- Seek to verified checkpoint entry offsets for bounded range scans and
  reuse the read buffer across index blocks.

- Add caller-selected log byte limits to full-log backup restore, checked
  before replay or destination staging.

- Plan bounded document index scans when explicit presence tests cover every
  indexed field and the filter implies any partial-index guard.

- Share checkpoint suffix overlays across snapshots of the same state.
  The first writer detaches a shared overlay before appending.

- Share checkpoint files and block directories across snapshots while
  preserving their logical reservations and captured views across rollover.

- Verify checkpoints with independent positional reads and reusable key
  buffers, removing one allocation per scanned entry.

- Verify full-log rebuild output against the replay digest before adopting an
  unwitnessed tail, without a redundant source log pass.

- Plan bounded document index unions and compound membership probes for
  disjunctions expressed with `Not` and `And`.

- Admit full-log rebuild output against caller-selected checkpoint file and
  block-directory limits before adopting an unwitnessed tail.

- Buffer sequential spill reads and offset-sidecar writes during bounded
  checkpoint rebuilds, and recheck buffered runs at the end of each pass.

- Add bounded full-log managed checkpoint rebuild for witnessed stores,
  including historical live-key and key-byte admission before tail adoption.

- Stream validated index candidates into the document query window while
  retaining per-ID deduplication, probe budgets, and validation error order.

- Retain only the requested sorted window during bounded document scans
  while still checking sort values for every match.

- Stream bounded document count and sum into aggregate groups without
  retaining all decoded matches.

- Resume interrupted retained generation retirement only after checking the
  selected replacement. Generic staging cleanup preserves these retirement
  stages, and maintenance verifies that selected file names still refer to
  the opened base, suffix and witness.

- Verify retained bases before maintenance by hashing the previously admitted
  byte range and checking the original trailer and exact EOF.

- Hash each authority-backed append once for both the pending authority
  record and the local witness.

- Verify the base during replay admission without computing per-value digests
  for lengths used only to account for intermediate live-state budgets.

- Stream detached file inspection and allocate values only for the final
  live rows returned to the caller.

- Authenticate the retained base during the suffix export's historical
  prefix comparison, eliminating a separate base verification pass.

- Authenticate detached suffixes during the discovery pass used by offline
  restore and streaming export, avoiding a separate checksum pass on success.

- Stream retained suffix exports to private staging and compare authenticated
  value digests without retaining entire suffixes or live value sets in memory.

- Check the retained base frame for impossible work or staging budgets
  before buffering a detached suffix or hashing it for offline restore.

- Size recovery scratch buffers to short admitted log and retained-base
  ranges while keeping the 64 KiB ceiling for larger inputs.

- Keep retained block-directory and suffix-overlay vector reservations
  within their configured entry and key limits.

- Plan scalar index probes for required predicates exposed by double
  negation, negated disjunctions, and negated `NotIn`.

- Use typed bounds implied by negated boolean expressions and membership
  predicates to select eligible partial document indexes.

- Reject suffix records that cannot fit the remaining overlay work budget
  before allocating replay batch metadata or computing per-value digests.
  The outer record checksum and witness still take precedence on rejection.

- Preflight sparse-index limits before opening a read-only retained candidate.
  Read-only and writable opens now detect more impossible block and anchor
  budgets using the base frame, before reading any suffix records.

- Reject insufficient detached replay work and staging budgets before
  loading retained base entries.

- Reject impossible offline restore work before collecting more suffix keys
  or scanning retained base values.

- Recognize presence and absence guards through negated boolean document
  filters when choosing eligible indexes.

- Reuse the retained-overlay batch merge when reopening a persisted suffix.

- Merge admitted retained-overlay batches in place when inserting many keys
  would otherwise shift the same entries repeatedly.

- Avoid repeated authority-directory synchronization for unchanged records.
  Each open file-backed authority retains one descriptor for the record it
  last verified and synchronized.

- Synchronize the local retained log and witness before finalizing a recovered
  authority intent, including when an interrupted witness write is already visible.

- Reject impossible retained-base totals and insufficient sparse-index
  budgets before replaying the suffix.

- Use nested path presence and absence, including directly negated existence
  tests, to select eligible document indexes.

- Add opt-in original-path cutover for witnessed ordinary stores with a
  durable old-reader fence and independent authority registration.

- Add a file-backed retained authority with durable compare-and-swap and
  cross-process locking.

- Rotate externally authorized retained generations and fence inactive
  reclamation using the independent authority revision.

- Prepare externally fenced retained catalogs with durable authority
  intents for bounded appends and exact recovery of uncertain outcomes.

- Preserve the typed controlled-cancellation outcome when a retained
  document callback returns an engine cancellation from a staged operation.

- Run bounded document transactions over imported and restored managed
  retained catalogs, including atomic indexes and raw-key writes.

- Back up a managed retained generation and restore it under an
  independently retained binding and explicit recovery limits.

- Copy a witnessed ordinary store directly into a verified managed retained
  catalog under explicit replay and generation limits.

- Add opt-in automatic managed retained compaction and reclamation on
  suffix pressure, with recovery of abandoned catalog stages on open.

- Resize managed retained recovery limits during a verified generation
  switch. A single caller-supplied recovery ceiling can cover either
  generation after an uncertain selection.

- Add managed retained catalogs with durable generation selection,
  bounded rebase, and explicit reclamation of the verified inactive slot.

- Create an independent writable retained generation from a verified base and
  optional detached suffix, under persisted recovery limits and a witness
  binding the exact committed suffix.

- Read an independently bound detached suffix through a bounded overlay of
  a verified retained base. Point and page reads apply ordered writes and
  tombstones without loading the complete base live set.

- Add read-only indexed access to verified retained candidates. Point lookups
  and ordered pages read through one captured base descriptor and verify
  touched blocks under bounded directory and result limits.

- Release the store lock when the last in-process store or checkpoint owner
  closes, even if a forked child still holds the descriptor before exec.
  Checkpoint handoffs share one descriptor for the same lock.

- Release the offline restore's private store lock before verification reopen
  and publication, including when a pre-exec child inherited the descriptor.

- Allow partial-index presence proofs when every branch of a nonempty required
  `Or` establishes the guard.

- Add ordered array reversal under the shared document array-work limit.

- Add ordered array truncation with the same transaction and work limits as
  other document array updates.

- Add an opt-in offline managed checkpoint rebuild that spills suffix state
  under caller-selected limits while preserving ordered key-count history.

- Validate rename destination traversal even when the source field is missing.

- Stream put, delete and atomic-batch values through a fixed-size buffer during
  log replay while retaining full record and value checksum validation.

- Reject incremental index-drop progress that would skip surviving index keys,
  rather than releasing the index name while those keys remain.

- Preserve the transaction-conflict marker on optimized standalone document
  reads and classify expiry during internal read-set validation as a deadline.

- Add opt-in generic staging-cleanup outcomes that distinguish calls which
  began no removals from failures after removal may have started.

- Exercise process termination at detailed managed-rebuild checkpoint and
  selection publication points, including acknowledged suffix recovery.

- Add opt-in offline managed-selection rebuild outcomes that distinguish
  checkpoint and selection publication attempts. Full-log recovery can have
  independent effects even when neither publication begins.

- Reuse the V3 checkpoint writer's log handle for its validated read view when
  their file identities match. Identity uncertainty keeps the independent view;
  V2, witness synchronization and the on-disk formats are unchanged.

- Add an opt-in detailed online reclamation result that classifies handoff
  publication and exchange failures separately from later cleanup failures.

- Add opt-in automatic-checkpoint enable/disable publication outcomes. The
  result classifies this call's configuration attempt without establishing
  store health; a publication-uncertain failure requires reopening.

- Add opt-in publication and exchange failure classifications for guarded
  online compaction. An exchange-uncertain result disables the online handle.

- Add opt-in failure classifications for consuming ordinary and checkpoint
  compaction handoffs, distinguishing candidate and exchange attempts.

- Add opt-in managed-rollover failure outcomes that separately identify
  attempts to publish the checkpoint and its persistent selection. A selection
  publication failure still disables the handle until recovery.

- Add opt-in publication outcomes for unmanaged checkpoint rollover. A failed
  post-publication switch retains the old view and returns no new digest.

- Add opt-in publication outcomes for format and legacy-copy upgrades,
  including independently verified empty legacy stores.

- Add opt-in publication outcomes to separate compacted copies on both
  writable stores. An uncertain checkpoint-backed copy does not return its digest.

- Add opt-in publication outcomes to independent checkpoint copies on both
  writable stores. An uncertain failure does not return the trusted digest.

- Release an ordinary transaction's private index snapshot after validation
  under the writer barrier, before its commit. Other snapshots remain stable;
  transaction admission stays held until completion.

- Classify ordinary-store group-commit admission and other failures before a
  request is queued as rejected by the detailed mutation and transaction APIs.
  Once queued, errors remain conservatively unknown even before append.

- Add opt-in structured outcomes for common document insert, replace,
  conditional update, delete and atomic bulk calls on both writable stores.
  They use the existing conservative transaction and synchronization rules.

- Add opt-in structured backup and restore publication failures. A
  `NotPublished` result concerns only this call; a destination may pre-exist
  and staging remnants may remain. Publication errors remain conservative.

- Add opt-in structured failures to direct key-value puts, deletes,
  compare-exchange, integer increments and atomic batches on both stores,
  including checkpoint conditional batches. Rejection concerns only the
  current mutation; an unknown outcome requires reconciliation before retry.

- Classify configured transaction log, live-key and checkpoint suffix limit
  failures as rejected before submission in the opt-in detailed interface;
  checkpoint maintenance may still have independent effects.
- Exercise competing transactions at a one-key quota boundary and make a
  private test-fixture reopen tolerate transient lock contention during tests.

- Add opt-in `transaction_detailed` on both writable stores and the document
  interface. It distinguishes callback/staging failures, pre-submission
  rejections, confirmed cancellation/deadline expiry and uncertain commit
  outcomes. Errors in the ordinary commit coordinator are conservative and can
  include rejections before append. Existing transaction APIs retain their prior error types.

- Release read-only checkpoint-view witness and anchor handles after validation,
  while retaining the writable store's witness checks. A versioned log without
  its witness rejects attempts to append, synchronize or verify as a writer.

- Share the V3 checkpoint writer's log handle with its metadata witness to
  reduce descriptor use while preserving full synchronization. V2 is unchanged.

- Add `is_transaction_conflict` for directly returned pre-commit conflict
  errors, distinguishing them from other `WouldBlock` errors whose outcomes
  can be uncertain. The helper does not roll back callback side effects.

- Check recovered reads and reopening in the recovery fuzzer. Exercise short
  file writes and completed synchronizations reported as interrupted, including
  failed retries and preserved uncertain outcomes; retain failed test fixtures
  for inspection. These checks do not establish physical power-loss safety.

- Add native macOS correctness CI for stable Rust and the minimum supported Rust version on Apple silicon. V3 metadata witnesses remain Linux-only.

- Gate Linux-only document compaction handoff tests and check that unsupported platforms reject those handoffs without changing the source data.

- Extend filesystem-error injection to reads, opens, writes, namespace operations, atomic batches and selected pairs of failures during cleanup. Verify that unrecognized marker-only remnants remain unchanged and never hide an unmarked top-level payload.

- Check acknowledged concurrent writers and both recovery orders after injected V2/V3 witness-write errors.

- Add concurrent backup and longer transaction-history models, plus a backup/restore reference-map fuzzer. Record the associated local recovery and failure campaigns with their scope and limitations.

- Exercise repeated synchronization errors and verify staging ownership and cleanup after errors stop.

- Add a Linux syscall-injection campaign for synchronization errors during initialization, ordinary and checkpoint-backed writes and maintenance, with recovery and publication checks.

- Add opt-in per-fixture cache-eviction advice to the clean-restart diagnostic, without dropping global caches.

- Extend the concurrent-write and clean-restart resource diagnostic with an optional checksum-verified SQLite WAL/FULL comparison.

- Check actual inode exhaustion during initialization, backup, restore and upgrade in the guarded tmpfs failure workflow.

- Model concurrent deletion, reinsertion, missing-key compare-exchange, ordered batches and reads across both writable recovery paths.

- Exercise actual kernel `ENOSPC` on an isolated, size-limited tmpfs for writes, backup, restore and upgrade; run the guarded check in a dedicated hosted workflow.

- Check kernel-enforced size failures during backup, restore and upgrade, including cleanup, source preservation and a complete retry.

- Check kernel-enforced file-size failures on V2/V3 stores, including returned errors, signal termination, preserved witnesses and fail-closed recovery.

- Extend the ordinary-store serial-history model to check concurrent compare-exchange outcomes alongside transactions, batches, reads and recovery; allow longer local campaigns.

- Add a Linux resource diagnostic for concurrent durable writes followed by repeated fresh-process recovery and value checks on the ordinary and checkpoint-backed stores.

- Avoid a redundant parent-directory sync after managed checkpoint selection or automatic configuration replacement has already been synchronized. Failed synchronization still retains cleanup ownership and reports the existing uncertain outcome.

- Make retired-stage tests tolerate a briefly held fixture lock while still requiring eventual cleanup and preservation of unsafe entries. Explicitly release fixture locks even if an inherited descriptor remains open, with regression checks.

- Check acknowledged writes from concurrent workers across process-kill races on V2/V3 and both writable recovery paths.

- Check sampled SQLite values and checksums after a clean reopen in the direct key-value benchmark, outside the measured timings.

- Extend the checkpoint-backed serial-history model with an independent write and a second reader, and permit longer local campaigns.

- Add a staging cleanup model fuzzer for malformed markers, unexpected payloads, symlinks and repeat cleanup; include it in the scheduled recovery workflow.

- Record a 96-run local byte-key comparison against SQLite, PostgreSQL and MongoDB, including latency distributions, durability settings and noise telemetry.

- Add deterministic process-kill checks for V2/V3 grouped independent writes, including a previously acknowledged write and partial grouped-record handling.

- Exercise actual atomic-batch process termination at log and witness I/O boundaries on both writable backends and record a local staging/restore comparison.

- Synchronize staging payload removal before deleting its ownership marker. Failed synchronization retains the marker for retry; already synchronized publication avoids a redundant sync, and unchanged cleanup no longer syncs the directory. Add initialization, backup, restore, upgrade and cleanup interruption checks; physical power-loss behavior remains unverified.

- Add a synthetic commit-recovery matrix covering atomic batches and independent record prefixes, torn V2/V3 witnesses, and both writable recovery paths.

- Add concurrent document deadline-race checks covering atomic indexes and raw keys, confirmed expiry, potentially uncertain operation timeouts, and clean reopen on both writable backends.

- Add an ARM64 Linux VM setup and a designated result directory for the independent Mac mini benchmark; development can continue against other commits while it runs.

- Add an external test-request workflow and a reproducible quieter-host document-query comparison with SQLite, PostgreSQL, and MongoDB.

- Persist a checkpoint-backed collection-deletion cursor after a full page, reducing repeated tombstone scans. The first cursor step upgrades the marked collection to metadata version 4, which older document readers reject; existing version 3 markers still resume. Final deletion verifies all namespaces are empty and removes the cursor atomically with metadata. Cursor records add log bytes and remain subject to the existing limits.

- Add irreversible, resumable collection deletion in bounded atomic steps. Starting a drop writes version 3 collection metadata that older document readers reject. Access to the affected collection is blocked until deletion completes; underlying transaction and recovery limits continue to apply.

- Make per-open aggregate snapshot reservation limits configurable and observable on both writable stores. Reductions below live reservations fail unchanged; supported compaction handoffs preserve limits, and reopening resets them.

- Add opt-in per-open independent key-value read admission, enabled with exclusive store access before sharing. Once enabled, at most 65,535 calls may be admitted, and saturated `get`, `get_many` and `scan` return `WouldBlock`. Reopening disables the limit. Checkpoint invalid read arguments now fail validation before store health is checked. Other read APIs have separate controls.

- Compare validated scalar filters without allocating encoded byte buffers, retaining the index encoding order and rejecting non-indexable values.

- Add bounded same-object array element matching for nested document filters, with a shared one-million-element visit limit and safe partial-index presence proofs. The new `DocumentFilter` variant requires exhaustive downstream Rust matches to be updated; no multikey index is added.

- Add per-open independent-write admission limits and status to both writable stores. The default and hard maximum are 65,535 calls; saturated admissions return `WouldBlock` before the storage lock or submission, even if a prior write left the store unhealthy. Transactions use their separate admission limit. Limits survive supported in-process compaction handoffs and reset on reopen.

- Add per-open encoded-byte and record-count limits and status for ordinary-store group commit. Limit reductions cannot undercut reservations; waiting writers recheck changed limits. Supported in-process ordinary compaction handoffs preserve the setting, while reopening resets it.

- Extend concurrent document serial-history and recovery checks to include pre-cancellation, cancellation after staging and cancellation racing a transaction.

- Include equality predicates in the shared 256-value, 4 MiB encoded-input and 1,000,000-comparison document-filter budgets. Filters that exceed the combined limits now fail even when an oversized branch would short-circuit; this changes previously accepted queries.

- Make pre-commit writer-barrier and checkpoint transaction state-lock waits observe cancellation and deadlines. Callback work, other lock waits and I/O remain cooperative and do not have a completion-time bound; a started commit retains its success or unknown-outcome semantics.

- Add sparse in-memory checkpoint lookup offsets while continuing to verify the complete SHA-256 block before every point read. [Paired measurements](docs/CHECKPOINT_LANDMARK_COMPARISON_2026_11_05.md) record modest median improvements, mixed tails and additional per-block memory.

- Document the conservative lifecycle for unmarked legacy staging paths; cleanup continues to retain them unless an operator separately establishes their role and redundancy.

- Enforce a checkpoint-backed store's per-open view byte and block limits while streaming explicit, managed and automatic rollover candidates. An over-limit candidate is now rejected before publication instead of leaving an unusable checkpoint at its destination. Independent `checkpoint_to` copies and compaction retain their previous behavior; these bounds are not total disk quotas.

- Reject existing zero-byte logs on ordinary open instead of silently treating an interrupted initialization as an unwitnessed legacy database. Explicitly verified empty legacy logs can be copied to a new witnessed store with `Store::upgrade_empty_legacy`; valid zero-byte legacy backups restore as new witnessed empty stores, changing their restored format and identity.

- Treat a dangling commit-witness symlink as an existing invalid entry instead of allowing store creation or legacy fallback.

- Plan bounded unions of complete compound index tuples for required scalar equality and `In` predicates. At most 256 distinct tuples are probed; excess, unindexable or incomplete predicates fall back safely. This adds access-path variants but does not introduce array-element matching or general boolean union planning.

- Limit each open store to 64 active transactions by default, with configurable lower limits and status reporting. New over-limit transaction calls now fail before their callbacks; the limit resets on reopen and does not bound total memory or direct writes.

- Record paired transaction-admission measurements and retain an unmerged atomic-counter experiment with mixed results and its failure-handling regression.

- Bound combined encoded JSON inputs from update conditions, set and array values, and min/max operands to 4 MiB. Previously accepted larger combined inputs now fail, and array-input limit error text has changed.

- Count encoded update inputs without producing a JSON buffer, using a portable exact string path and retaining `serde_json` number formatting. Record the large-input cost and paired optimization measurements.

- Add checked multiplication, set-if-missing, typed scalar minimum/maximum and non-overlapping field rename updates. `DocumentUpdate` is now non-exhaustive, so downstream matches must include a wildcard arm.

- Allow each open store to set and inspect its transaction reservation limit, preserving it across guarded compaction while rejecting reductions below active reservations. The limit resets on reopen and is not a total-memory quota.

- Stream grouped statistics during complete scans while preserving scan and filter error precedence.

- Add opt-in scoped cleanup for matching retired-store stages, with full current-log verification, lock and contents checks, restartable ordered removal, worker status and process-kill tests. Legacy generic stages and named previous paths still require inspection; no total quota or power-loss guarantee is implied.

- Add bounded grouped statistics for up to 16 signed integer fields, with exact 128-bit sums, counts, minima, maxima, approximate means and transaction snapshot validation.

- Add cooperative cancellation and optional deadlines for key-value and document transactions on both writable stores. FIFO waiters can cancel while queued; cancellation reported before commit is distinct from an I/O error with an unknown outcome.

- Add optional, stoppable expired-snapshot reapers for both writable stores, with busy-read protection and worker status and failure reporting.

- Plan bounded unions of deduplicated scalar `In` probes on eligible single-field indexes, including safely implied partial indexes, while preserving aggregate scan limits and transaction read-set checks.

- Add optional whole-log and checkpoint admission limits to read-only checkpoint recovery, checking log length before full-prefix verification and preserving suffix limits.

- Add bounded document `In` and `NotIn` value-membership predicates, sharing input and comparison limits with array predicates. The planner treats a singleton indexable `In` as a required equality and may use presence implications. These new `DocumentFilter` variants require downstream exhaustive matches to be updated; array filter limit error text has changed.

- Run the cross-engine smoke on the Ubuntu 22.04 hosted image while MongoDB 8.0 rejects the Linux 7.0.0 kernel observed on GitHub's Ubuntu 24.04 runner.

- Capture bounded, password-redacted diagnostics when a disposable benchmark server exits or fails to become ready.

- Record repeated compound-range comparisons with SQLite, PostgreSQL and MongoDB, and add a disposable cross-engine CI smoke workflow.

- Plan compound equality-prefix ranges only when required predicates also prove all later indexed fields are present.

- Defer scheduled reclamation on a proven pre-compaction maintenance-lock conflict and expose a deferral count; ambiguous I/O and cleanup failures still stop the worker.

- Stream bounded collection-query filtering and retain only the requested window for unsorted results, while preserving full validation and error precedence. Record paired performance and fuzz evidence.

- Add per-open checkpoint file and block-directory admission limits, preserved across writable-store rollover and blocking compaction handoffs.

- Publish a partial-index comparison against verified SQLite plans, including raw results and an observed execution-order effect.

- Select partial indexes for complete equality tuples and single-field ranges only when required query predicates prove the partial condition.

- Harden metadata fault-test fixture reopens against transient inherited locks during parallel process-kill tests.

- Plan exact equality queries on complete compound index tuples without omitting documents missing unconstrained fields.

- Plan bounded single-field scalar range queries with intersected bounds and stable ID-order results.

- Record and retain a rejected scan-exhaustion optimization after mixed before-and-after measurements.

- Plan nonunique single-field equality queries over complete index ranges, with candidate and byte budgets across pages.

- Fail closed when an indexed document exceeds its size limit, even when it also exceeds the remaining page budget.

- Add bounded array membership, any/all and exact-length document query predicates. These new `DocumentFilter` variants require downstream exhaustive matches to be updated.

- Add an opt-in, stoppable ordinary-store reclamation worker with log-size and growth thresholds and explicit handoff/cleanup failure reporting.

- Record verified online compaction retention-versus-reclamation timings and named log lengths.

- Harden checkpoint fault-test fixture reopens against transient inherited locks and extend reclamation cleanup-failure checks.

- Hold the replacement store's write barrier while reclaiming its predecessor, preventing an uncertain concurrent write during cleanup.

- Add opt-in guarded online compaction with post-handoff reclamation of the redundant previous store, explicit cleanup-error reporting, and preserved staging on failure or unwind.

- Publish paired planner metadata-reuse results and repeat, including observed tail regressions. Exercise the planner comparison harness in CI.

- Reuse transaction-scoped collection metadata when a planned query probes its selected index.

- Record a paired scan, planned-query, explicit-index and SQLite document comparison, including raw samples and VM noise.

- Add opt-in rule-based unique-equality index selection for bounded filtered document queries, with a scan fallback and access-path reporting.

- Exercise atomic document-array, unique-index and raw-key commits under every V2/V3 append cut and selected synchronization and metadata failures.

- Add atomic bounded JSON array push, add-unique, remove and first/last pop updates to both document backends. These new `DocumentUpdate` variants require downstream exhaustive matches to be updated.

- Check concurrent document, index and raw-key transactions against real-time serial histories and recovery on both writable backends.

- Publish paired document-scaling and concurrent shared-snapshot measurements, including SQLite, tail regressions and raw samples.

- Ordinary-store snapshots share immutable index roots; writes copy a shared root when necessary, with generation and identity checks before publication. Logical snapshot budgets and storage guarantees remain in force.

- A reproducible contention harness compares concurrent two-key transactions and point reads while retaining bounded reader-latency samples.

- Recorded a rotated before/after document-read comparison and repeat across growing indexed collections, including raw latency samples and VM interference.

- Standalone ordinary-store document reads avoid copying the full key index while preserving conservative conflict detection, value verification, uncertain-write handling and shared active-read admission.

- The embedded document comparison can preload an indexed collection, verify it after reopening, and record process high-water RSS, store format and file sizes.

- Recorded workspace-overlay document recovery checks and a selected-syscall diagnostic for the initial document comparison.

- Expanded online-compaction source-failure checks and recorded longer compaction, index and schema model-fuzz runs.

- Concurrent increment histories verify acknowledged writes across repeated guarded compaction handoffs and reopen.

- An initial single-client JSON-document comparison records raw SQLite, PostgreSQL and MongoDB results and the limits of the workload and adapters.

- Experimental opt-in Linux ordinary-store compaction can prepare and catch up a copy while guarded callbacks continue, then pauses callbacks for verification and atomic exchange. The previous store is retained; logical caps, error boundaries and format implications are documented.

- Resumable document schema migrations validate bounded batches, persist progress and enforce both active and pending schemas on concurrent writes until publication.

- Resumable incremental document index builds and drops persist bounded progress, coordinate with concurrent writers, and publish or remove indexes atomically. Collection metadata advances to version 2; see the document guide for uniqueness and recovery semantics.

- An opt-in, stoppable background worker schedules managed checkpoint checks and reports errors without changing the underlying rollover or durability contract.

- A blocking Linux checkpoint-store compact-and-replace handoff retains the prior log and preserves managed selection, automatic checkpoint settings and per-open limits. Its process tests do not establish power-loss behavior.

- A blocking Linux compact-and-replace handoff uses a verified sibling and atomic directory exchange, retains the old copy, preserves per-open limits, and rejects stale lock descriptors. Failure and process-kill tests do not establish power-loss safety.
- Experimental document collections, JSON schemas, atomic CRUD/bulk updates, conditional operators, compound/unique/partial indexes, bounded queries, index verification and repair, basic aggregation and ID lookup over the existing transaction engine. See the document guide for limits and compatibility.

### Added

- Opt-in persistent automatic checkpoint rollover when a checkpoint-store suffix limit would be exceeded. Two engine-owned slots are safely reused while snapshots retain open files; recognized abandoned stages are cleaned on managed open. This does not reclaim the live log or bound total memory or disk.

- Optional whole-log, historical live-key count and historical live-key byte limits during managed-selection rebuild. These are per-call logical limits, not total-memory or persistent project quotas.

- Backup, restore, upgrade, checkpoint and separate-copy compaction synchronize destination directory ancestry before reporting success. An ancestor-sync error after publication reports an uncertain destination; injected failures cover each level.

- A reproducible comparison of managed and unmanaged checkpoint rollover, including the cost of persisting selection and observed VM interference.

- Managed checkpoint publication and recovery synchronize each directory ancestor needed to retain the selected paths; injected ancestor-sync failures fail closed.

- Explicit full-log rebuilding of managed checkpoint selections when the previous checkpoint is unavailable or its suffix exceeds managed limits. The operation holds the store lock and rejects malformed selection metadata, but its in-memory recovery is not resource-bounded.

- Opt-in managed checkpoint selection with synchronized atomic replacement, fail-closed reopening, fault injection, and process-interruption checks. The selection file and its directory are trusted metadata; ordinary `Store` and older revisions do not enforce it. Automatic scheduling and physical power-loss validation remain open.

- A reproducible process-RSS and creation-time comparison for ordinary and checkpoint-backed snapshots.
- On-demand reclamation of expired, idle checkpoint-backed snapshots, skipping views with active reads.
- Bounded process-local checkpoint-backed snapshots, with stable point and paginated reads across later writes and checkpoint rollover, explicit cancellation and optional operation-boundary deadlines.
- A reproducible checkpoint range-width transaction benchmark with a SQLite comparison and post-reopen verification.
- Bounded complete-range validation for checkpoint-backed read-set transactions. Scans observe their entire requested range, allowing writes outside it while detecting phantoms and changes beyond a returned page.
- Optional checkpoint-backed transaction validation for observed point versions, allowing unrelated writes to proceed. Retained dependencies share the transaction reservation budget.
- Operation-boundary deadlines for checkpoint-backed conservative and FIFO transactions, including timed queue admission and a distinct pre-commit expiry result. Commit I/O errors remain potentially uncertain.
- Optional FIFO admission for checkpoint-backed transactions. The queue orders participating callbacks and commits; other transactions and writes remain outside it and can still cause conflicts.
- Conservative optimistic transactions for the checkpoint-backed store, with staged point/range operations, shared staged-record reservations and atomic synchronized commits. Any intervening mutation conflicts.
- Atomic conditional batches for the checkpoint-backed store, applying an ordered batch only when all bounded point-value conditions match. This does not detect ABA changes or validate ranges.
- Verified separate-copy compaction for the checkpoint-backed store, streaming live keys and producing a separately trusted checkpoint for the copy without rebuilding full source or target indexes. Source mutations wait; switchover and log reclamation remain manual.
- An optional per-open whole-log byte limit for the checkpoint-backed store, enforced before recovery adoption and serialized writes. Checkpoint rollover does not reclaim log space; the limit is not a persistent project quota.
- Bounded, consistent multi-key reads for the checkpoint-backed store, preserving order and duplicate keys while excluding concurrent mutations during each read.
- Full-log backup for the checkpoint-backed store, and streaming record validation during backup, restore and format upgrade without materializing a full key index. The backup format and its independent verification requirements are unchanged.
- Bounded checkpoint-store recovery of a complete unacknowledged tail, validated and synchronized before adoption. Incomplete records and suffix-limit failures leave the log and witness unchanged; recovery synchronization errors remain uncertain.
- Explicit live checkpoint rollover that verifies and switches the checkpoint-backed store without releasing its exclusive lock. Checkpoint selection and the independently trusted digest remain the caller's responsibility.
- Explicit checkpoint rollover for the checkpoint-backed writer, streaming its verified base and bounded suffix into a new checkpoint while retaining the historical key-count peak. Reopening with the separately trusted digest clears the overlay; rollover is not automatic and still hashes the full log prefix.
- An experimental writable checkpoint-backed store with a bounded suffix overlay, serialized synchronized key operations, conditional updates, increments and atomic blind batches. It requires manual checkpoint rollover and does not provide total-memory limits.
- A read-only recovered checkpoint view that validates and replays a bounded witnessed suffix into an in-memory key overlay, with ordered scans and fail-closed handling of unacknowledged tails.
- Explicit release of privately owned compaction staging locks before reopening or publication, preventing an inherited descriptor from delaying the handoff.
- In-flight log-byte reservations allow independent writes to share a sync under the per-open log-length cap without oversubscription.
- The resource-limit comparison can measure the log-length cap as well as the live-key byte cap.
- A paired overlay-filesystem comparison records throughput and latency tradeoffs for grouped writes under the log-length cap.
- Grouped synchronization for existing-key updates under live-key count or byte caps; membership-changing operations remain serialized.
- A paired overlay-filesystem benchmark recording the grouped capped path's throughput, tail latency and median-latency tradeoffs.
- An optional per-open cap on live key bytes, enforced during serialized mutations and every historical recovery state, including ordered batch operations. It is a logical key-byte limit, not a process-memory or project quota.
- A paired workload for comparing uncapped writes with the live-key byte cap, including post-reopen verification and VM noise telemetry.
- Optional transaction deadlines with typed pre-commit expiry, timed FIFO admission and tests that preserve unknown outcomes for commit I/O errors.
- Fork/exec lock-lifecycle tests and an explicit process-ownership policy for stores and historical checkpoint views.
- A persistent V3 mixed-record compatibility fixture, including its separately stored metadata witness.
- A larger concurrent serial-history check spanning all transaction modes, including unexpired deadlines, with recovery after every history.
- Explicit, cooperative cleanup of newly tracked backup, restore, upgrade, checkpoint and compaction staging data. It uses versioned ownership markers and parent-directory advisory locks, skips unrecognized entries, and leaves older unmarked staging paths for manual review.
- Optional FIFO admission for read-set transaction commits, with bounded queue and failure/panic wake-up handling. It orders only participating transactions and can increase median latency or retries. A short model-fuzz run is recorded in `benchmarks/results/2026-11-04-read-set-fifo-fuzz.json`.
- An opt-in serializable read-set transaction mode that validates point reads and complete scan ranges, allowing unrelated writes to avoid conservative conflicts. Read dependencies and validation work are bounded; absent-key insert/delete cycles that restore absence need not conflict. Two short model-fuzz campaigns are recorded in `benchmarks/results/2026-11-03-read-set-fuzz.json`.
- A two-key transaction comparison against SQLite, including per-operation latency, retry counts, validation after reopen and observed tail-latency regressions.
- An additional FIFO transaction comparison recording both lower disjoint-key tail latency and higher median latency and shared-key retry costs in the sampled workload.
- Upgrade staging and publication process-kill tests for V2 and V3 sources, plus injected parent-directory sync failure and a regression test for staging-lock release with duplicated descriptors.
- Process-kill checks at backup and restore staging and publication boundaries, including successful retry or reopening on the running OS. Interrupted staging can leave private files or directories containing data; physical power loss is not tested.
- Process-kill tests during synchronized compaction staging and immediately after publication but before parent-directory sync. The first can leave a private staging directory; the second sees a complete copy on the still-running OS. Neither is a physical power-loss test.
- A per-open-store 64 MiB aggregate budget for encoded records staged by concurrent transactions, with admission before staging and reservation cleanup on replacement, completion and unwind. The budget excludes other allocations and is not a total-memory quota.
- Explicit read-only snapshot cancellation and optional monotonic deadlines checked at creation and operation boundaries. Expired snapshots can be reclaimed on later snapshot admission or an explicit reaping call; no background timer runs and ongoing I/O is not interrupted. Transaction lifetimes are unaffected.
- A sequential reference-model check for 128 short concurrent histories combining both transaction modes, atomic batches, independent writes and bulk reads, with recovery checked after every history.
- Separate-process checkpoint-index memory and lookup benchmarks, including the substantial historical-view lookup penalty and the measured improvement from smaller verified blocks.
- A paired separate-copy compaction comparison using independently built revisions, raw timings, content checks and VM-noise telemetry.
- A shared-lock historical checkpoint reader that keeps a bounded block directory, verifies each index block on access, and reads values from the verified log prefix. It does not replay or validate the tail and is not a live writable index. A short 297,135-input fuzz run is recorded in `benchmarks/results/2026-11-03-checkpoint-view-fuzz.json`.
- Paired warm-cache checkpoint versus full-replay measurements, including checkpoint creation cost, individual runs, Linux noise telemetry and observed outliers.

- Explicit witnessed-store index checkpoints with a separately trusted SHA-256 digest, historical key-peak enforcement, non-overwriting publication and suffix replay. Checkpoint opening still hashes the covered log prefix and loads the index into memory; checkpoints are plaintext derived data, not backups.
- A checkpoint parser fuzz target and fixed V2/DB02 index fixtures, including forged-checkpoint and unknown-codec cases.
- Atomic ordered multi-key write batches, encoded as one synchronized `DB02` record with individually checked nested records. Older revisions cannot open logs containing `DB02`; witnessed V2/V3 stores are required.
- Bounded optimistic serializable read-modify-write transactions with point/range reads, read-your-writes, rollback on callback failure and conservative store-wide conflict detection. Callbacks are never automatically retried. A preliminary 440,108-input recovery fuzz run included a valid DB02 seed; provenance and limits are recorded in `benchmarks/results/2026-11-04-atomic-batch-fuzz.json`.

- Bounded, process-local read-only index snapshots with stable paginated scans and lifetime tied to the open store. Per-store limits cover active snapshot count and aggregate copied keys/key bytes; they do not cap total memory.
- Optional per-open log-file length limits with serialized mutation admission, concurrent oversubscription checks, rejection before replay and unknown-outcome handling. The limit is not persistent and does not cover memory or other files.
- Optional per-open live-key count limits, with serialized admission, existing-key updates and reusable slots after deletion. Recovery enforces the cap on every historical prefix; this is not a process-memory guarantee.
- Verified separate-copy compaction that rechecks the source log/index, copies live keys, reopens and verifies the destination, and publishes without overwriting. Mutations are blocked during copying; the source remains intact and memory remains unbounded.
- Ordered byte-key scans with exclusive bounds, pagination, and per-page limits of 1,024 entries and 32 MiB of key/value bytes. Each page captures the index at one instant; pages do not share a transaction snapshot.
- Synchronized single-key compare-exchange for conditional put/delete, serialized against concurrent writers; mismatches make no write and I/O failure retains unknown-outcome semantics.
- Synchronized signed 64-bit atomic increments using checked arithmetic and little-endian encoding, with missing keys treated as zero.
- Bounded multi-key reads capturing one index state, with input ordering, missing-key and duplicate-key handling.
- Concurrent multi-key operation histories checked against a sequential model and recovery, plus backup tests for every truncation and single-byte corruption position, competing restores, symlink destinations, and directory-sync failure after publication. A 363,780-input recovery fuzz campaign found no crash or sanitizer failure.

- A ten-engine local comparison with 264 repeated measurements across mixed/read/write/CRUD workloads, 36 paired CPU-affinity runs, eleven successful process-restart checks, raw evidence and documented wins/losses.
- Optional MongoDB, Turso, RocksDB, LMDB, DuckDB and FoundationDB benchmark adapters, a separately versioned Python SQLite control, pinned optional dependencies, and disposable localhost-only server orchestration.
- Read-only Linux CPU, I/O, memory-reclaim and steal telemetry, bounded quiet checks, child CPU affinity, reproducible result summaries, and protocol/CRUD CI checks. Storage-engine behavior and durability settings are unchanged.

- A 192-run V2/V3/SQLite latency comparison with raw distributions, source/binary hashes, observed wins and losses, and V3 fault/fuzz/restore verification evidence.

- V3 metadata-backed commit witnesses on supported Linux filesystems: one full inode `fsync` covers records and the witness before publication and acknowledgement. V2 and legacy stores remain readable and writable.
- Verified non-overwriting `Store::upgrade_format` copies, persistent V2 fixtures, log-only rollback detection, metadata fault/panic and delayed-sync tests, and exhaustive small append/witness crash-state combinations.
- A repeatable latency matrix that rotates baseline/candidate/SQLite order across direct and loopback workloads and records source/binary hashes.

- An experimental Rust key-value engine with `put`, `get`, and `delete` operations.
- Checksummed append records, synchronized writes, reopen recovery, and a single-process ownership lock.
- Concurrent-reader and serialized-writer coordination, plus tests for corruption, incomplete records, and abrupt process termination.
- GitHub Actions checks for formatting, linting, and tests on the minimum supported Rust version and stable.
- Architecture notes, a competitor feature inventory, a benchmark plan, and a prioritized roadmap.
- An attribution and notices file, versioning policy, and automated GitHub release workflow.
- A regression test that rejects unknown on-disk record versions without modifying the log.
- Instructions for trying the Apache-licensed Rust library from a Git dependency.
- A storage and transaction contract distinguishing current behavior from proposed guarantees, with a rule against optimizations that violate durability, isolation, or recovery.
- A README progress view and a prioritized assessment of proposed performance and database features.
- Design goals for safe project scale-to-zero, including draining, recovery, ownership, and cold-start testing.
- Project isolation threat boundaries, proposed protection layers and tiers, and validation requirements.
- Initial deterministic fault injection for partial appends, simulated disk-full/sync failures, short reads, writer panics, and controlled concurrency.
- Experimental checksummed full-log backup/restore that refuses to overwrite existing destinations.
- A local closed-loop key-value benchmark harness for the prototype and bundled SQLite; it is a narrow baseline, not a general performance ranking.
- Raw results and environment details for an initial small SQLite comparison.
- Benchmark p99.9, maximum, and per-client latency reporting to expose rare stalls and skew.
- Bounded group commit for concurrent single-key writes, with tests for shared synchronization, failure, panic, admission limits, and backup coordination.
- Raw before/after benchmark runs against the prior engine and SQLite, including per-client and tail latency details.
- Configurable benchmark value sizes for exploring workloads beyond small 64-byte values.
- A reusable warm-cache recovery benchmark with non-overwriting fixture preparation.
- Buffered log replay with the same record checks and tests for interrupted reads, truncation, corruption, and backup validation across buffer boundaries.
- Targeted writer wake-ups with periodic leadership rechecks and tests for delayed handoff, failed batches, poisoned locks, and capacity waiters.
- Clean-build recovery and writer comparisons, including SQLite and raw latency distributions across several workloads.
- A large-write interference benchmark that checks small-write latency alongside the prototype and SQLite.
- Vectored group appends, bounded off-lock write preparation, and shorter index read-lock lifetimes, with partial-I/O, reservation, and concurrent-history tests.
- Raw clean-build results for large-write interference and several concurrent key-value workloads, including observed regressions and SQLite comparisons.
- New-format logs with a synchronized, checksummed commit witness; boundary-truncation, witness corruption, crash-boundary, legacy-upgrade, and backup/restore tests.
- A non-overwriting `Store::upgrade_legacy` operation that copies and verifies a legacy store into the new format without modifying its source.
- A loopback key-value comparison harness for the prototype, SQLite, PostgreSQL, and Redis with explicit durability settings and checksum validation.
- Raw loopback comparison results and abrupt-process-restart checks for the prototype, SQLite, PostgreSQL, and Redis.
- A coverage-guided recovery fuzz target with synthetic legacy and witnessed seeds, plus scheduled and manually triggered CI fuzzing.
- A repeatable restore drill that verifies a point-in-time backup in a separate temporary location.

### Changed

- Store captured checkpoint range keys in packed buffers and reserve their budget in bounded quanta. Limits and complete-range validation remain in force; unused reservations are released before the page is returned.
- Restore and upgrade explicitly release private staging locks, preventing a duplicated descriptor from unnecessarily extending the staging lock after successful release. Long-lived store-lock fork/exec behavior remains to be specified.
- Separate-copy compaction synchronizes bounded groups of ordinary `DB01` records, rebuilds the target index by reopening, and still verifies the copy before publication. Grouping does not make compaction online or bound its total memory.
- Historical checkpoint views use smaller verified index blocks and bounded prefix summaries. Ambiguous prefixes require a verified block read before choosing a search branch. The on-disk checkpoint format and trusted-digest requirements are unchanged. A 171,991-input model-based search fuzz run is recorded in `benchmarks/results/2026-11-03-checkpoint-order-fuzz.json`.
- Successful commits skip condition-variable notifications when no writer is waiting; synchronization and failure wake-ups remain intact.

- Incomplete log tails and a missing log for an existing store now fail closed without silently truncating or recreating the log.
- Readers can continue using the previous indexed value while a writer synchronizes; successful mutations still sync before becoming visible and returning.
- Store initialization synchronizes the created directory path and ancestors; power-loss behavior is not yet proven.

### Limitations

- This is a prototype, not a production database. SQL, document queries, automatic live compaction, bounded writable-index memory, network access, and distributed features are not implemented; transactions are a bounded prototype. Backup files are unencrypted and retain deleted historical values.

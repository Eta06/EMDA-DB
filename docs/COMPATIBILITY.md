# Compatibility through 1.0.0-rc.1

This inventory covers 0.8.0 (`09d5af8e`), 0.9.0 and the RC1 additions. It applies to
a single authoritative worker per project. The [RC1 baseline](../benchmarks/results/2026-12-21-rc1-review/#contracts) is frozen for release review.
Stable 1.x guarantees start with 1.0.0.
A successful connection tells you which protocol the server accepts.
It cannot establish support for a particular operation or project profile.

After 0.9.0, management gateways accept an optional `client_issuer_crl`
alongside `client_crl`. Upgrade gateways before configuring the new field.
Older gateways reject it. Keep both checks in force during rollback by
routing through a compatible gateway.

## Pick a deployment

| Capability | Ordinary | Economy |
| --- | --- | --- |
| Store layout | Separate data and SQL stores | One managed checkpoint store with separate KV, document and SQL namespaces |
| KV | Enabled | Enabled by `economy_data_bytes` |
| Collections | Enabled on unsharded projects | Set `economy_documents: true` |
| SQL | Enabled on unsharded projects | Set `economy_sql: true` independently of documents |
| Packed SQL | Requires the corresponding build and project configuration. Incompatible with `store_key_file` or `kv_shard` | Unsupported |
| Native store encryption | Configure `store_key_file` | Unsupported. Protect the storage volume separately |
| Fixed KV shards | Only KV get, put and delete for data requests. No key listing, conditional writes, or batched KV reads/writes | Unsupported |
| Capacity | Per-store log and live-index limits | Shared byte quota, maintenance reservations and temporary copies |
| Backup | Use a coordinated project backup for both stores | Back up the data log. Restore offline and rebuild its selection |
| Reclaim | Economy administration does not apply | Project transition, grant zero by default, other requests can receive `busy` |

### Upgrade from 0.8.0

Version 0.9.0 retains protocol version 1 and the 0.8 storage formats.
Remove `packed_sql` from fixed KV shards before startup. Earlier versions
could accept that unused setting. A shard still refuses SQL operations.
Use regular PEM files for server certificates, keys and the management
gateway's `client_ca` bundle. The optional gateway `client_crl` also
requires a regular file containing DER. A SIGHUP now
reloads the TLS pair from the configured paths as well as any external
credential policy. Check the two outcomes separately. Follow the
[rotation guide](SELF_HOSTED_SERVER.md#live-listener-certificate-rotation)
for workers that receive private copies of their credentials at startup.
Keep a verified backup until you have tested recovery.

Do not enable economy mode over existing ordinary data. Do not point an
ordinary server at a managed economy directory as a rollback procedure.
Restore a known backup into a separate destination. See the
[operator checklist](OPERATIONS.md), [profile settings](SELF_HOSTED_SERVER.md#economy-project-data)
and [economy limits](../deploy/harbor/README.md#economy-sql).

## Rust build profiles

The default library includes the local engines, documents and SQL. The
three optional library features below can be combined independently.

| Feature | Adds |
| --- | --- |
| `remote-client` | Rust TLS client |
| `encrypted-backup` | Encrypted archives, native encrypted stores and project recovery |
| `packed-sql` | Packed SQL APIs. Check the project restrictions above |
| `server` | Worker binary and fixed KV shard support. Includes `remote-client` and `encrypted-backup` |

Run `bash scripts/check_feature_matrix.sh 1.85.0` with the minimum Rust
toolchain and stable installed. It checks eight library combinations
and the server with and without packed SQL. For each combination it also
compiles the downstream consumer tests on stable, since the SQLite test
dependencies require Rust 1.89 or later. CI and the release workflow
execute the tests with the packaged feature set separately.

The [Rust consumer test](../tests/public_consumer.rs) compiles downstream
calls for conditional KV writes, document changes and parameterized SQL
with checkpoint reopen. The original smoke test passed on 0.8.0 and the 0.9 alpha.
The [0.9 source fixture](../tests/public_consumer/v09.rs) also compiles
complete literals for `CollectionSchema`, `FieldRule`, `SqlLimits` and
`remote::ClientOptions`. It matches every variant of `FieldType`, `SqlValue`,
`SqlError`, `remote::Operation` and `remote::Error` without a catch-all.
These forms compile on tag v0.9.0 (`dc6ed8e4`) and on the current branch.
Adding a field or variant to these types, or marking them non-exhaustive,
can break downstream source. Review such changes explicitly before
updating the fixture. The test does not cover every public symbol, field
type or trait implementation.

To replay the v0.9.0 source contract, copy only its standalone tests into
a scratch directory. The current consumer also calls APIs added after v0.9.0.
Run that full suite separately on the candidate.

```sh
scratch=$(mktemp -d)
git archive v0.9.0 Cargo.toml Cargo.lock src examples tests/fixtures scripts/tests/fixtures | tar xf - -C "$scratch"
cp tests/public_consumer/v09.rs "$scratch/tests/public_consumer.rs"
(cd "$scratch" && cargo test --locked --test public_consumer)
(cd "$scratch" && cargo test --locked --all-features --test public_consumer)
```

In a disposable v0.9.0 copy, adding `#[non_exhaustive]` to `SqlValue`
and `remote::ClientOptions` produced E0004 and E0639 respectively in
the fixture. The standalone fixture passed two default tests and three
with all features on the released source on macOS arm64.

Each run created its own files. For compatibility with existing files,
see the [upgrade trials](UPGRADE_DRILL.md).

The library targets Unix. We exercise Linux x86_64 and macOS arm64.
The downloadable [Linux package](LINUX_RELEASE.md) enables `server` and
`packed-sql`. A feature available in the binary may still require project
configuration or a specific filesystem. Lens is a separate macOS build.

## Clients and wire

| Consumer | Compatibility boundary | Verification |
| --- | --- | --- |
| Rust library | Rust 1.85 for library and server builds. Rust 1.89 for SQLite tests and examples. Review struct literals and exhaustive enum matches on each pre-1.0 update. | Locked builds and [change notes](../CHANGELOG.md) |
| Python and Node | Preserve the call shapes and protocol constants in the 0.8 baseline. Node function length alone cannot constrain optional arguments. | [Signature and wire tests](VERSIONING.md#client-compatibility-fixtures) and [live pairings](UPGRADE_DRILL.md#sdk-pairings) |
| TLS worker and Harbor ingress | Protocol 1, JSON envelope up to 256 KiB. Sessions can terminate after a refusal. Upgrade both before enabling new calls. | [Request protocol](SELF_HOSTED_SERVER.md#tls-and-request-protocol) |
| Lens | Requires conditional KV operations for edits. A read followed by a value comparison cannot detect intervening changes that restored identical bytes. | [Packaged client checks](../apps/lens/README.md) |
| Harbor Web | Imported usage files are snapshots. Live controls require the local bridge. Resolve unknown maintenance outcomes before another attempt. | [Control and import paths](../apps/harbor/README.md) |

A 0.7 client does not gain conditional updates by connecting to a newer
server. Never fall back to an unconditional edit on rejection. Key paging,
conditional writes, and batched KV reads/writes do not apply to fixed-layout
KV shards.

After 0.9.0, unsharded ordinary and economy projects also support
`kv_get_many` and [atomic `kv_put_many`](SELF_HOSTED_SERVER.md#writing-kv-pairs-atomically). Upgrade every worker and ingress on the route first.
Older releases reject these operations with `invalid_request`. Retire the
session. Never split either operation into separate requests as a fallback.
`kv_put_many` writes standard `DB02` atomic batch records and adds no new
on-disk format. See [mixed-version checks](UPGRADE_DRILL.md#batched-kv-and-mixed-versions).

SQL over TLS does not support standalone CREATE INDEX, DROP INDEX or DROP TABLE.
Check [SQL coverage](SQL_ORACLE.md) before moving a schema.

## Recovery and rollback

1. Preserve the original log identity, witness and checkpoint paths.
   A file copy that omits Linux extended attributes can lose the V3
   commit witness. Follow the [format table](VERSIONING.md#independent-compatibility-boundaries)
   and [stored fixtures](../tests/fixtures/README.md).
2. Stop writers and reconcile unresolved outcomes. Exercise restore on a
   disposable copy first. Use [cross-host restore](../benchmarks/results/2026-12-12-cross-host-restore)
   for a move between incompatible witness formats.
3. Verify application-visible state before opening admission. Rehearse
   the [clean upgrade](UPGRADE_DRILL.md) and the
   [interrupted writer case](UPGRADE_DRILL.md#process-loss-during-the-070-upgrade).
   Neither covers a physical power interruption.

## Evidence status

Each row states what an automated test checks.
Results apply to the named formats and operations only.

| Contract | Automated evidence | Not established |
| --- | --- | --- |
| Reading 0.9.0 stores | [Frozen files](../tests/fixtures/mixed-v09/README.md) for documents, SQL and KV in ordinary, economy and native encrypted stores. Later writes and economy reclaim are included | Synthetic fixtures cover selected schemas and workloads |
| Encrypted recovery | [0.9 project archives and checkpoints](../tests/fixtures/archive-v09/README.md) exercise full, earlier and replica restore paths, wrong keys, swapped members and damage | Socket capture, segment shipping and candidate commands require separate drills |
| Optional layouts | [Packed projections and fixed shard witnesses](../tests/fixtures/optional-v09/README.md) cover authentication, appends, rebuild, reshard and refusal of retired sources | Synthetic V2 data. Repeat real service cutover with the candidate. |
| Returning to 0.9.0 | For the fixture workload the current engine writes the log, witness, base and run bytes that 0.9.0 wrote, including edits after an upgrade | Other operations, encrypted writes and reclaim output are not compared byte for byte |
| Older formats | [Legacy, V2, V3, retained, 0.8 economy and 0.8 archive files](../tests/fixtures/README.md). [Unknown log markers](../tests/future_log_format_guard.rs) are refused without changes | [Mixed V3 stores](../tests/fixtures/mixed-v3/README.md) include documents and SQL. Metadata tests require Linux with xattr support |
| Wire protocol 1 | [0.7, 0.8 and candidate examples](VERSIONING.md#client-compatibility-fixtures) through the Rust parser and both SDKs | `kv_get_many` and `kv_put_many` have no released baseline |
| Python and Node calls | [0.8 signature baseline](../scripts/tests/fixtures/sdk_api_v08.json) and [candidate additions](../scripts/tests/fixtures/sdk_api_rc.json). The 0.9.0 SDKs have the same public calls as 0.8.0. [Node consumer checks](../scripts/tests/test_node_consumer.py) cover option names, argument validation and optional parameters | Unknown option names may be ignored. The offline transport cannot prove live revocation enforcement |
| Rust source | [0.9 literals and exhaustive matches](../tests/public_consumer/v09.rs) | Most public symbols and trait implementations |

On 2026-12-13 the mixed test passed on macOS arm64 with the source trees
of v0.8.0, v0.9.0 and `41ce2e16`. Debug builds of v0.9.0 and `41ce2e16`
also read each other's stores after later edits and after economy
reclaim. Native encrypted stores passed the same exchange without reclaim.
These were source builds, not the published archives. For the subsequent Linux source run see below. For released Linux servers see the
[package rehearsal](../benchmarks/results/2026-12-13-linux-package-rehearsal).

On engine revision `e6d9ba15` the following suite passed 20 tests on
macOS arm64 and 38 on Linux x86-64 (Rust bookworm container). Linux ran
18 additional metadata witness tests. Both platforms passed all seven
mixed-store checks against the [fixture digests](../tests/fixtures/mixed-v09/SHA256SUMS).
The ten feature builds passed on macOS with Rust 1.85 and the default
consumer toolchain. The SDKs at that revision passed the original nine offline API, wire and
frame checks with Node and Python. These counts predate the atomic write
example at `b4f5d6e2` and the [API fixture](../scripts/tests/fixtures/sdk_api_rc.json)
at `107391db`.
Including the bulk-read and wake examples, all 11 SDK checks and 11 Rust
protocol tests passed.

```sh
bash scripts/check_feature_matrix.sh 1.85.0
cargo test --locked --features server,packed-sql --test public_consumer \
  --test economy_v08_fixture --test encrypted_v08_fixture \
  --test mixed_v09_fixture --test retained_format_fixture
# Linux only
cargo test --locked --features server,packed-sql --test metadata_witness
```

## Trust bundle change after 0.9

Before upgrading, [check all CA dates](SELF_HOSTED_SERVER.md#live-listener-certificate-rotation).
Harbor requires a regular worker CA file. Rust PEM clients, ingress worker
routes and management client trust reject any out-of-window certificate
in the bundle, including a dormant overlap root. The new
`Client::with_ca_pem_and_server_crl` checks dates and leaf revocation.
The additive [`Client::with_ca_pem_and_server_chain_crls`](SELF_HOSTED_SERVER.md#rust-server-certificate-revocation)
also checks the intermediate using a second list. The existing constructors
retain their behavior. Prebuilt Rust root stores still require caller-managed expiry.

### Post-0.9 configuration, CLI and disk compatibility

On-disk log (`EMDALOG2`/`EMDALOG3`, `DB01`/`DB02`), witness (`EMDAWIT2`),
checkpoint (`EMDAIDX1`/`EMDAIDX2`), selection (`EMDASEL1`/`EMDASEL2`) and
delta (`EMDADLT2`) formats are unchanged from 0.9.0.

Harbor ingress now checks KV, document, administrative and scoped SQL grants
before waking or contacting a worker. Align ingress and worker grants before
upgrading. All shards in a layout must share the same worker CRL policy, and
a live replacement cannot weaken it.

Older 0.9.0 binaries strictly reject unknown configuration fields. Remove
these post-0.9.0 settings before rolling back:

- Worker `server.json`: `economy_admission_wait_ms`, `economy_reclaim_wait_ms`,
  `economy_point_reads`
- Harbor ingress: `worker_crl`, `worker_issuer_crl`
- Harbor router (`deploy/harbor/route.py`): `check_server_crl`,
  `check_server_crl_chain`
- Management gateway: `client_issuer_crl`

Offline CLI additions unavailable on 0.9.0 are `emda-server verify-plain-log`
and `emda-server rebuild-economy-data ... --luks2-volume-uuid UUID` (Linux).

## Pre-freeze inventory at 64810519

Relative to v0.9.0, the Rust library adds `get_many_bounded` to both stores
and, with
`remote-client`, `Client::with_server_crl` and `kv_get_many` on the client
and session. The doc-hidden
`CheckpointStore::open_managed_with_delta_point_reads` is an internal tuning
entry point excluded from the supported API. Python exposes `kv_get_many` and Node exposes `kvGetMany` on
unsharded clients and sessions. At `64810519`, the Cargo feature declarations
were unchanged.
The removed `from_hex` helper belonged to the server binary's internal
protocol module. The [1.0 decisions](VERSIONING.md#10-compatibility-decisions)
preserve exhaustive matches and complete public literals.

On macOS arm64 all ten feature combinations compiled, 35 Rust tests passed
across the consumer and seven fixture suites, and all 11 SDK checks passed
with Node and Python. Only the digest check runs for the mixed V3 fixture
on macOS. Use Linux for xattr behaviour.

```sh
bash scripts/check_feature_matrix.sh 1.85.0
cargo test --locked --features server,packed-sql --test public_consumer \
  --test archive_v09_fixture --test economy_v08_fixture --test encrypted_v08_fixture \
  --test mixed_v09_fixture --test mixed_v3_fixture --test optional_v09_fixture \
  --test retained_format_fixture
python3.15 -m unittest scripts.tests.test_sdk_api_contract \
  scripts.tests.test_sdk_wire_compat scripts.tests.test_sdk_frame_parity
```

Require Node on PATH and check for zero skips. Also run
`python3.15 -m unittest scripts.tests.test_node_consumer` for four additional
offline checks, including the newer `serverCrl`, `kvGetMany`, `kvPutMany` and
`sqlReadAll` concurrency options.

The [Rustdoc surface comparison](../benchmarks/results/2026-12-13-rust-surface/)
at `2d89c7ac` found the five additions above and no other changes in
the rendered signatures and implementation headers on macOS arm64 and
Linux x86-64.
The downstream consumer now checks duplicate byte accounting and exact
budget boundaries on both stores, rejects empty remote reads locally
and compiles the session and CRL signatures. Repeat on the final
candidate, including Linux-specific APIs.

### Changes after 64810519 (through 107391db)

Additional surface changes landed after the `64810519` inventory and
`2d89c7ac` Rustdoc comparison:

- **Rust library (default features):** adds
  `CheckpointStore::write_batch_detailed_until`. The [public consumer](../tests/public_consumer.rs)
  verifies deadline refusal and persistence on both stores.
- **Rust library (`remote-client`):** adds `remote::KvPutEntry` (publicly
  constructible struct with `deny_unknown_fields`), `Client::kv_put_many`,
  `Session::kv_put_many`, `Client::with_ca_pem_and_server_crl` and
  `Client::with_ca_pem_and_server_chain_crls` (all compiled in
  [public_consumer.rs](../tests/public_consumer.rs)). `remote::Operation`
  remains unchanged for exhaustive matches.
- **Internal `#[doc(hidden)]` exclusions:** adds
  `CheckpointStore::start_delta_maintenance_worker_with_replay` and crate-root
  `verify_plain_log` alongside `CheckpointStore::open_managed_with_delta_point_reads`.
- **Cargo features:** the four feature names remain unchanged, while
  `remote-client` now also enables optional `x509-cert` (`0.2.5`) for PEM
  trust-bundle date checks.
- **Python and Node SDKs:** Python adds `kv_put_many` on `Client` and
  `Session` and `check_server_crl_chain=False` on `Client`. Node adds
  `kvPutMany` on `Client` and `Session`, `Client({ serverCrl })` and
  `PartitionedProject.sqlReadAll` concurrency (1–4). The
  [API fixture](../scripts/tests/fixtures/sdk_api_rc.json) captures both
  Python CRL defaults and the batch methods. The
  [Node consumer](../scripts/tests/test_node_consumer.py) checks batch
  encoding and rejection before send.

### RC1 packaging through `88db7d62`

The Rust crate, Python distribution and Node package now identify the
1.0.0-rc.1 prerelease. Check the bundled [license](../LICENSE) when
redistributing. Cargo uses `license-file`, Python declares
`LicenseRef-EMDA-DB-1.0` and Node points to its packaged `LICENSE`.
These manifest changes have no effect on stored bytes or protocol 1.

The [RC1 review](../benchmarks/results/2026-12-21-rc1-review/) records the Rustdoc and trait comparison,
consumer checks and old-reader and rollback results. Review any change to
this baseline before tagging and repeat affected checks on replacement archives.
The inventory alone does not certify the candidate.

Track acceptance in the [release plan](RELEASE_PLAN.md).

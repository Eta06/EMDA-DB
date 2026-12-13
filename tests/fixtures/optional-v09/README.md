# Packed SQL and fixed KV shard fixtures written by 0.9.0

The [generator](generate.rs) ran in an export of tag `v0.9.0`
(`dc6ed8e403da002dd173d1ae54f40aa174f5e7d4`) on macOS arm64 (`Darwin arm64`,
Rust 1.100.0) on 2026-12-13. All table names, keys, values, and test keys are
synthetic. Preserve these files and their [digests](SHA256SUMS). Add a new
fixture directory for an intentional format change.

## Exact persistence boundaries

1. **Packed SQL (`packed-sql` feature) — distinct persisted format (`EMDASPK1`)**
   - Canonical SQL data stays in a standard witnessed plaintext `Store`
     (`EMDALOG2`/`EMDAWIT2` here, seeded from the checked-in
     [empty V2 log](../v2-empty-records.log)).
   - The packed projection file (`events.pack`) uses a distinct binary layout:
     8-byte magic `EMDASPK1`, 8-byte LE bound log length, 32-byte SHA-256 of
     that canonical log prefix, UTF-8 table name, block directory (`rows`,
     `len`, IEEE CRC-32), column-encoded block payloads (`BOOL = 0`,
     consecutive primary-key `RUN = 128`, and 1/2/4/8-byte signed LE integers),
     and a trailing 32-byte HMAC-SHA256 tag over
     `"EMDA managed SQL projection v1" || SHA256(body)`.
   - The public synthetic test HMAC key is `[51u8; 32]`.

2. **Fixed KV shards (`server` feature) — no distinct log or witness magic**
   - Fixed KV shards do **not** introduce a separate log or witness binary
     format. Each shard stores standard `EMDALOG2`/`EMDAWIT2` (or V3 /
     native encrypted) `Store` files under a paired `data/` + empty `sql/`
     project layout.
   - The exact persisted compatibility boundary is:
     - Reserved placement witness key `\0emda.kv-shard.v1` in `data/`, holding
       strict JSON (`#[serde(deny_unknown_fields)]`) for
       `KvShard { layout, index, count }`.
     - Empty paired `sql/` store (reuses the checked-in
       [empty V2 store](../v2-empty-records.log) in tests).
     - Server-namespaced `K<utf8-key>` entries in `data/`, owned by
       `u64::from_be_bytes(SHA-256(key)[..8]) % count == index`.
     - Cutover retirement overwrites `\0emda.kv-shard.v1` with
       `{"retired_by":"<64-hex>","source_index":<index>}`, which fails strict
       `KvShard` decoding and blocks reopening as a live shard.
     - Reshard fence files (`reshard-cutover-pending` and
       `reshard-checkpoints.json`) block serving via
       `kv_shard::require_servable`.

## Files

| Files | Contents |
| --- | --- |
| `packed-sql.log`, `packed-sql.state` | V2 SQL store with table `events` (4 rows covering `RUN`, `BOOL`, and 1/2/4/8-byte integers including `i64::MIN`/`i64::MAX`) |
| `events.pack` | Authenticated `EMDASPK1` projection bound to `packed-sql.log` under public test key `[51u8; 32]` |
| `shard0.log`, `shard0.state`, `shard1.log`, `shard1.state` | 2-shard `events-v1` fixed KV shard `data/` stores with `\0emda.kv-shard.v1` witnesses, UTF-8/empty/binary values, overwrite, and tombstone history |
| `shard0-retired.log`, `shard0-retired.state` | `shard0` after authentic `v0.9.0` `cutover_checkpoints` appended the retired `\0emda.kv-shard.v1` witness |

## Automated checks

The [integration test](../../optional_v09_fixture.rs) verifies:

- All nine files match [SHA256SUMS](SHA256SUMS), `events.pack` carries
  `EMDASPK1` and binds `packed-sql.log`'s exact length and SHA-256, all store
  logs/states carry `EMDALOG2`/`EMDAWIT2`, and `shard0-retired.log` extends
  `shard0.log`.
- With `--features packed-sql`: attaches the released `events.pack` without
  modifying any file; appends SQL updates/deletes/inserts producing v0.9.0's
  exact log digest and overlays the tail onto the released `events.pack`;
  rebuilds a non-consecutive-PK `EMDASPK1`; detaches on `ALTER TABLE RENAME
  COLUMN`; reproduces v0.9.0's `packed-sql.log`, `packed-sql.state`, and
  `events.pack` byte for byte; and refuses wrong keys, tampered magic/body/tag,
  truncation, wrong table names, mismatched stores, and damaged logs without
  modifying files.
- With `--features server`: binds and reads both released shards with empty
  `sql/` stores without modifying files; appends KV updates/deletes/inserts
  producing v0.9.0's exact shard log digests and reshards `events-v1` (2
  shards) into `events-v2` (3 shards) via `kv_shard::prepare`; reproduces
  v0.9.0's `shard0` and `shard1` bytes identically; and refuses missing/wrong
  shard bindings, non-empty initial stores, the retired v0.9.0 witness,
  cutover fence markers, dirty reshard sources, and damaged logs without
  modifying files.

This does not cover V3 xattr logs, native encrypted shards, coordinated
project archives, encrypted checkpoints, or live TLS server processes.

## Replay on `v0.9.0`

Use a disposable scratch directory outside the repository with its own target
directory:

```sh
scratch=$(mktemp -d)
git archive v0.9.0 Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$scratch"
cp tests/optional_v09_fixture.rs "$scratch/tests/"
cp -R tests/fixtures/optional-v09 "$scratch/tests/fixtures/"
(cd "$scratch" && CARGO_TARGET_DIR="$scratch/target" \
  cargo test --locked --features server,packed-sql --test optional_v09_fixture)
rm -rf "$scratch"
```

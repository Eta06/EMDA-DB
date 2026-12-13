# Project archives and encrypted checkpoints written by 0.9.0

The [generator](generate.rs) ran in an export of v0.9.0
(`dc6ed8e403da002dd173d1ae54f40aa174f5e7d4`) on macOS arm64 with rustc 1.100.0
and `--locked`. All names and values are synthetic. Preserve these files and
their [digests](SHA256SUMS). Add a new fixture for a new format.

| Files | Contents |
| --- | --- |
| `checkpoint/manifest` | Live project checkpoint at data offset 70407 and SQL offset 822 |
| `project/` | Stopped-project archive (`data.emda`, `sql.emda`, `manifest`) taken after more writes to both stores |
| `ordinary/` | V2 store log and sidecar, with an encrypted index checkpoint followed by a log tail |
| `native/` | The same content in a native encrypted store |

The data store holds binary, empty and 70,000-byte values (so its archive spans
two encrypted chunks), documents, an overwrite and a delete. The SQL store holds
one table with inserted, updated and deleted rows.

## Public test keys

Each key is 32 consecutive byte values. They protect nothing.

| Key | Bytes |
| --- | --- |
| Project archive and manifests | 0–31 |
| Encrypted index checkpoints | 32–63 |
| Native store log | 64–95 |

The [test](../../archive_v09_fixture.rs) restores to bytes 96–127. That key is
not part of the frozen files.

Index checkpoints also need their digest, kept apart from the file:

- `ordinary`: `d22377adc3d7c8da97abf67028ce9a752d6d0ffced294840f1bd047d95bb8d18`
- `native`: `aab4a8289193892ba37d4877a68f510253012f66d4071d6c64761a6ed09061d7`

The test also freezes a SHA-256 of every live entry, internal keys included, for
each recovered store. v0.9.0 computed these and restored both project states
before the files were kept.

## What the test covers

- Full, earlier-checkpoint and replica restores return the exact contents.
- Index checkpoints open their stores, replay the tail and leave the files as
  released.
- Wrong keys, wrong digests, bit flips, truncation, extension and swapped
  members are refused. Project restores leave no destination.

This does not cover packed SQL, fixed KV shards, log segments, the server
commands, or a checkpoint taken over the replication socket. Generation and the
test ran on macOS only.

## Generate again

Run from the repository root with dependencies cached. Use a separate target
directory: `git archive` sets old modification times, so Cargo can reuse a
binary from another export.

```sh
scratch=$(mktemp -d)
git archive v0.9.0 Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$scratch"
cp tests/fixtures/archive-v09/generate.rs "$scratch/examples/archive_fixture.rs"
(cd "$scratch" && CARGO_TARGET_DIR="$scratch/target" cargo run --locked --offline \
  --features encrypted-backup --example archive_fixture -- "$scratch/out")
```

Encryption salts and new store identities are random, so archives, manifests,
the native store and its checkpoint digest differ between runs. The ordinary
log, sidecar, checkpoint digest and all entry digests stay the same. Do not
replace the committed files to make a newer implementation pass.

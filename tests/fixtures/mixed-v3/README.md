# V3 documents, SQL and KV written by 0.9.0

The [generator](generate.rs) ran in an export of v0.9.0 (`dc6ed8e4`) on
Linux x86_64 and ext4, in the `rust:1-bookworm` image (Rust 1.100.0), on
2026-12-13. That release created the V3 identity and wrote every file.
All names and values are synthetic. Preserve these files and their
[digests](SHA256SUMS). Add a new fixture for a new format.

| Files | Contents |
| --- | --- |
| `ordinary.log`, `ordinary.witness` | The ordinary [mixed-v09 workload](../mixed-v09/workload.rs) in a V3 store |
| `economy.log`, `economy.witness`, `base.bin`, `run.bin`, `selection.bin` | Managed V3 store with documents, isolated SQL and KV in an inline base, one run and an unpublished tail |
| `commit.state` | Identity anchor of both stores. V3 never changes it |
| `empty.log` | The log of the new store, before any record |

A `.witness` file holds the 36-byte `user.db.commit.v3` xattr of its log.
Git does not keep xattrs, so the [test](../../mixed_v3_fixture.rs)
restores it before opening a store. The first boundary of a new store has
the same bytes as `commit.state`.

On Linux the test checks that the current engine

- reads both stores and refuses invalid edits without changing them
- appends the log bytes and boundary that v0.9.0 wrote for the same edits
- reclaims the economy log into a new V3 log with its own boundary
- repeats the workload from `empty.log` and produces the released bytes
- refuses a missing or corrupt boundary and a truncated log

Other platforms only check the digests. The fixture does not cover packed
SQL, encryption, fixed KV shards, project archives, a running server,
other filesystems or power loss.

## Reproduce

Use Linux and a scratch directory on a filesystem with user xattrs. This
runs the test against v0.9.0, then creates new stores. Their identity is
random, so their bytes differ from the checked-in files.

```sh
scratch=$(mktemp -d -p /var/tmp)
git archive v0.9.0 Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$scratch"
cp tests/mixed_v3_fixture.rs "$scratch/tests/"
cp -R tests/fixtures/. "$scratch/tests/fixtures/"
cp tests/fixtures/mixed-v3/generate.rs "$scratch/examples/mixed_v3.rs"
mkdir "$scratch/stores" "$scratch/out"
cd "$scratch"
export CARGO_TARGET_DIR="$scratch/target" TMPDIR="$scratch"
cargo test --locked --test mixed_v3_fixture
cargo run --locked --example mixed_v3 -- write stores out
```

To exchange stores between two revisions, build the example in an export
of each with separate target directories. Run `check`, `advance`,
`advance-reclaim` and `check-advanced` on one absolute directory. On
2026-12-13 v0.9.0 and `f71af4fb` read each other's stores after `write`
(current to release), `advance` and `advance-reclaim` (both directions).

# Documents, SQL and KV written by 0.9.0

The [generator](generate.rs) ran in an export of v0.9.0 (`dc6ed8e4`) on
macOS arm64. All names and values are synthetic. Preserve these files and
their [digests](SHA256SUMS). Add a new fixture for a new format.

| Files | Contents |
| --- | --- |
| `ordinary.log`, `ordinary.state` | V2 store with KV, documents and SQL |
| `economy.log`, `economy.state`, `base.bin`, `run.bin`, `selection.bin` | Managed store with KV, documents and isolated SQL. It has an inline `EMDAIDX2` base, one `EMDADLT2` run, an `EMDASEL2` manifest and an unpublished tail |
| `native.log`, `native.state` | The ordinary content in a native encrypted store. The public test key is bytes 0 through 31 |

The [workload](workload.rs) includes schema rules, unique, compound and
partial indexes, an unfinished index build, SQL keys, defaults, checks,
foreign keys, column migrations, and binary, null and extreme values.

Both plaintext stores start from the checked-in empty V2 log. The shared
identity makes their bytes reproducible, so the
[test](../../mixed_v09_fixture.rs) can check both directions.

- The current engine reads the released files, refuses invalid edits
  without changing them, resumes the index build, writes and reclaims.
- The current engine repeats the workload and must produce the bytes
  v0.9.0 wrote, before and after the later edits. Manifest paths and file
  names differ. Encrypted bytes use random nonces and are only read.

This does not cover V3 metadata, packed SQL, fixed KV shards, coordinated
project archives, encrypted checkpoints or a running server.

## Replay on a released version

The same test passes unchanged on v0.8.0 and v0.9.0. Use separate target
directories. Cargo can reuse a binary from another export because
`git archive` sets old modification times.

```sh
scratch=$(mktemp -d)
git archive v0.9.0 Cargo.toml Cargo.lock src examples tests/fixtures | tar xf - -C "$scratch"
cp tests/mixed_v09_fixture.rs "$scratch/tests/"
cp -R tests/fixtures/. "$scratch/tests/fixtures/"
(cd "$scratch" && CARGO_TARGET_DIR="$scratch/target" \
  cargo test --locked --features encrypted-backup --test mixed_v09_fixture)
```

To exchange stores between two binaries, copy `generate.rs` to
`examples/mixed_fixture.rs` in each export and build that example with
`encrypted-backup`. Run `write`, `check`, `advance`, `advance-reclaim` and
`check-advanced`, or the `native` actions, on one absolute directory.

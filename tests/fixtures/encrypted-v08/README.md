# Encrypted v0.8.0 fixture

`backup.emda` is a 392-byte synthetic encrypted backup created by the actual
v0.8.0 Rust library. The source revision is tag `v0.8.0`, commit
`09d5af8ed21d9321fe5eb7a0a1f674ba11cda18b`.

- Archive SHA-256: `be12fcca9d430426bfd350028e141fb488220c1c3da5faec67491b1b5925230f`
- Verified logical log length: 264 bytes
- Public test-only key (hex): `000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f`

The source store puts `alpha=superseded`, replaces it with `alpha=current`,
puts and deletes `deleted=historical`, then puts an empty value, binary key
`00ff` with value `00ff01fe0080`, and `greeting=hello from v0.8.0`. The exact
live state is therefore the binary entry, `alpha`, `empty`, and `greeting` in
bytewise key order. All names and values are synthetic.

## Reproduce the logical fixture

Run from the repository root with the v0.8.0 dependencies already cached:

```sh
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
git archive 09d5af8ed21d9321fe5eb7a0a1f674ba11cda18b Cargo.toml Cargo.lock examples src | tar -x -C "$scratch"
cp tests/fixtures/encrypted-v08/generate.rs "$scratch/examples/generate-encrypted-v08.rs"
CARGO_INCREMENTAL=0 \
CARGO_PROFILE_TEST_DEBUG=0 \
CARGO_PROFILE_DEV_DEBUG=0 \
CARGO_NET_OFFLINE=true \
CARGO_TARGET_DIR="$scratch/target" \
cargo run --manifest-path "$scratch/Cargo.toml" \
  --example generate-encrypted-v08 \
  --features encrypted-backup --locked --offline -- "$scratch/backup.emda"
```

The generator uses only v0.8.0 public APIs and verifies the new archive. Backup
encryption chooses a fresh random salt on every run, so regenerated ciphertext
has a different hash while containing the same 264-byte logical log and state.
The committed `backup.emda` is immutable; do not replace it to make a future
implementation pass.

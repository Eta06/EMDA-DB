# Superseded record damage covered by a 0.9.0 fold

Synthetic negative fixture from `v0.9.0` (`dc6ed8e403da002dd173d1ae54f40aa174f5e7d4`)
on macOS arm64. The generator changes one bit at log offset 48 after
opening the base. That byte belongs to the overwritten value of `key`.
A new delta and fold both succeeded on 0.9.0, as did reopening and
reading both current values. The resulting EMDAIDX1 digest covers all
124 log bytes, including the changed byte. No customer data was used.

To reproduce from the repository root with the tag available, run in
a disposable directory on macOS so the default plain writer uses V2.

```sh
d=$(mktemp -d)
git archive v0.9.0 Cargo.toml Cargo.lock src tests/fixtures examples | tar -xf - -C "$d"
cp tests/fixtures/fold-damage-v09/generate.rs "$d/examples/historical_fold.rs"
(cd "$d" && cargo run --locked --example historical_fold)
```

From `historical/data/` the fixture keeps the selected *.emda-base as
`base.bin`, plus the original selection, log and witness. New runs use
fresh log IDs and absolute paths, so the digests vary. The Rust regression
test relocates only the selection path and its checksum in a private copy.
The upgrade matrix copies just the log and witness for a physical scan
with the candidate. Both tests require a record checksum error even with
the matching SHA-256 of the damaged log.

Run `cargo test --locked --features server --test verify_plain_log`.
The one-bit reversal in the test is a control for these known synthetic
bytes. Never attempt this on a real store. Preserve the suspect generation
and compare with independent application records and verified backups.

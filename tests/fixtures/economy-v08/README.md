# Economy store written by 0.8.0

The [generator](generate.rs) ran in an export of
`09d5af8ed21d9321fe5eb7a0a1f674ba11cda18b` (v0.8.0) on macOS arm64.
The V2 log and witness are portable files. The original lock was empty.
The fixture contains only synthetic byte strings. Preserve the originals
and [digests](SHA256SUMS) when adding new formats.

The first selection points at an inline base after a fold. The second
selects the same base plus one published run. Both are read with the
same final log and witness. The first reader must replay more of the
suffix. The second must combine the base, run and uncheckpointed tail.
Their visible state must agree, including the run tombstone, a key
overwritten in the tail, binary data, an empty value, and values at
64 and 65 bytes.

The [integration test](../../economy_v08_fixture.rs) copies the files
into a new private directory for each case. It verifies each manifest
checksum before rebasing the absolute paths and recomputing that
checksum. This only handles these two known, trusted test layouts.
Production restore uses the supported server commands.

To inspect how the fixture was made, from the repository root run the
following on macOS with default settings. IDs, paths and file hashes
will differ on regeneration. Do not replace the committed files.

```bash
set -eu
work=$(mktemp -d /private/tmp/emda-format.XXXXXXXX)
git archive v0.8.0 Cargo.toml Cargo.lock examples src | tar xf - -C "$work"
cp tests/fixtures/economy-v08/generate.rs "$work/examples/generate.rs"
(cd "$work" && cargo run --locked --example generate)
ls "$work/data"
```

The generated `*.emda-base` and `*.emda-run` were copied as `base.bin`
and `run.bin`. The saved `selection-v1` and final `data/checkpoint.selection`
became `selection-v1.bin` and `selection-v2.bin`. The log and witness
retain their original names. Run `cargo test --locked --test economy_v08_fixture`
from the current tree to check the committed examples.

# SQL retention for repeated ORDER BY terms

macOS 27.0 arm64, rustc 1.100.0. Each fresh process created a new ordinary
store with 512 rows containing identical 4,096-byte text values. The query
ordered by that column 64 times with LIMIT 1 OFFSET 511. Each run checked
that the only returned integer was 511. The process measurement includes
table construction, the query and cleanup.

| Source | Trial 1 peak RSS bytes | Trial 2 | Trial 3 |
|---|---:|---:|---:|
| eb3c756a | 146636800 | 146653184 | 146702336 |
| 16a2ea11 | 13107200 | 13058048 | 13058048 |

The new simple select plan retains the first occurrence of each bound
column and expression output position. Once a comparison ties, comparing
the same value with a different direction or NULL placement cannot change
the order. The previous top-K heap could retain 512 copies of 64 keys of
4 KiB each. Removing 63 duplicates saves 126 MiB of text payload.
Distinct wide columns can still be expensive. This does not measure joins,
aggregates, TLS, or general SQL memory use.

To reproduce, save [the test](sort_memory.rs) and run the following in
a private clean export of each revision with the test at `tests/sort_memory.rs`.
The original trial used the same export with the updated `src/sql/exec.rs`
for the second set. See the before and after files for timing extracts.

```sh
export CARGO_PROFILE_TEST_DEBUG=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
cargo test --locked --test sort_memory --no-run --message-format=json >build.json
binary=$(python3 -c 'import json; print(next(m["executable"] for m in map(json.loads,open("build.json")) if m.get("executable")))')
for trial in 1 2 3; do /usr/bin/time -l "$binary"; done
```

# Decode lowercase wire hex on 16-key atomic writes

On Linux x86-64 the median time to parse the whole JSON request and
decode its 16 values of 4 KiB fell 4.2–6.0% in three runs. B won 25 of
36 paired samples. On macOS arm64 the same change ranged from a 0.5%
decrease to a 2.1% increase, winning 13 of 36. We kept the portable
implementation for the Linux measurements. The 64-byte control varied
in direction. These are elapsed microseconds per request in a release
test binary, excluding TLS, admission, storage, sync and scheduling of
other requests. They cannot establish a throughput or tail latency gain.

| Host | Value bytes | Run 1 A → B | Run 2 A → B | Run 3 A → B |
|---|---:|---:|---:|---:|
| Linux | 4096 | 136.627 → 130.916 | 140.639 → 132.198 | 144.803 → 137.638 |
| Linux | 64 | 9.645 → 8.823 | 8.789 → 9.509 | 9.640 → 8.790 |
| macOS | 4096 | 15.708 → 15.869 | 15.105 → 15.036 | 14.923 → 15.232 |
| macOS | 64 | 1.601 → 1.608 | 1.576 → 1.570 | 1.566 → 1.579 |

A uses the ae66c403 digit match. B computes the nibble and the excess
outside both ASCII ranges independently. Any nonzero excess rejects the
whole chunk. The output buffer overlap rules and the 512-byte chunk
size are unchanged. The shared decoder test checks every possible pair
against the scalar table at the beginning and end of a 17-byte output.
Both instrumented builds passed all 19 protocol tests. On macOS the
regular server also passed 11 live Python atomic and conditional tests.

## Reproduce

Use a disposable export of the revision containing this report. Both
arms run in the same binary and call the same parser. The extra code
exists only in the export. From the repository root run

```sh
e=benchmarks/results/2026-12-14-hex-decode
out=$(mktemp -d)
git archive HEAD | tar xf - -C "$out"
git show ae66c403:src/remote/wire_hex.rs >"$out/base.rs"
cp "$e/prepare.sh" "$e/bench.rs" "$e/build.sh" "$e/report.py" "$out/"
cd "$out"
sh prepare.sh
# Linux with the pinned Rust image already cached
sh build.sh >linux.log 2>&1
# On macOS use the same export with rustc 1.100.0
CARGO_INCREMENTAL=0 cargo test --locked --release --features server,packed-sql --bin emda-server protocol:: -- --test-threads=1 --nocapture >mac.log 2>&1
```

Repeat the test commands twice more with separate log names. The archived
logs keep only BENCH lines. Run `python3 report.py *.log` in the evidence
directory. Fields are bytes per value, round, phase, arm, repetitions and
total ns. Phases 0 and 1 alternate A/B and B/A over 12 rounds. Phase 2
clones the owned hex string before each decode and alternates arms by
round. Phase 3 parses and discards the request on even rounds. These
controls have different allocation lifetimes and cannot be subtracted
to obtain exact component costs. The first Mac run overlapped a separate
debug build. Repeats used the same release executable.

# Preparing Rust SDK write requests

On macOS arm64 with rustc 1.100.0, preparing a 64-key request with
1 KiB values took 46% less time. The client now borrows keys and
uses the server's hex encoder with one reusable buffer. For that
request the intermediate hex payload drops from 128 KiB across
64 strings to 2 KiB of scratch by construction. The output frame,
duplicate check, and input values still occupy memory. RSS and heap
allocation counts were not measured.

A is `555dec1e`. B is the change in this directory's introducing
commit. Width zero denotes a single `Operation::kv_put`. Other widths
use the atomic `kv_put_many` encoder. Each number is the median of eight
process means in ns per complete length-prefixed frame. The change
column compares the two medians.

| Width | Bytes/value | A ns | B ns | Change |
|---:|---:|---:|---:|---:|
| 0 | 64 | 393 | 359.5 | -8.5% |
| 0 | 1024 | 1415.5 | 920 | -35.0% |
| 0 | 65536 | 67235.5 | 37645 | -44.0% |
| 1 | 64 | 462 | 402 | -13.0% |
| 16 | 64 | 2982 | 2047 | -31.4% |
| 64 | 64 | 10590.5 | 6993 | -34.0% |
| 16 | 4096 | 69880 | 37220 | -46.7% |
| 64 | 1024 | 74285.5 | 39937 | -46.2% |
| 1 | 130000 | 134082 | 75851.5 | -43.4% |

The timed loop includes operation construction, validation, JSON
serialization and dropping the frame. One untimed frame per cell
provides the byte count and SHA-256. All frame identities matched.
The regression test in `src/remote/batch_tests.rs` separately compares
bytes with an owned representation for mixed sizes and escaped keys.

No sockets, TLS, server work, disk commits or retries are timed. Both
builds use the same fixed cell order on a shared Mac. A smaller change
such as the 64-byte point case may be sensitive to background noise.
For batch calls, hex conversion now runs inside request serialization
and therefore counts against the client's timeout. The frame limit
still applies before any transmission.

## Replay from the repository root

Use a fresh scratch directory for each invocation of the build script.
The probe is appended to a disposable copy to reach private encoders.
The original run reused a Cargo target for dependencies across builds.

```sh
set -eu
d=benchmarks/results/2026-12-14-rust-put
work=$(mktemp -d)
mkdir "$work/base" "$work/change"
sh "$d/build.sh" "$work/base" 555dec1e A
sh "$d/build.sh" "$work/change" "$(git log --diff-filter=A -1 --format=%H -- "$d/probe.rs")" B
cp "$d/review.py" "$work"
cd "$work"
for round in 1 2 3 4; do
  for program in base/A change/B change/B base/A; do
    "./$program" >sample
    sed "s,^,${program##*/} ," sample >>results.txt
  done
done
python3 review.py
```

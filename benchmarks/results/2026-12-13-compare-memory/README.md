# Large conditional KV read memory

macOS arm64, debug build with server and packed-sql. Each invocation opened
the same disposable store and hashed one 16 MiB value in a read-set
transaction. Fixture preparation ran in a separate process. Each digest
matched the original bytes. The copy arm uses the former transaction GET
followed by SHA-256. The stream arm uses the new checksum-verified digest
reader with a 64 KiB scratch buffer. Both paths use the same binary.

In both repetitions, maximum RSS fell from 19.375 to 3.375 MiB for Store
and from 19.4375 to 3.5 MiB for CheckpointStore. [Raw byte counts](rss.log)
come from macOS `/usr/bin/time -l`. The benchmark includes open and read
validation, with no TLS, concurrent traffic, writes, encryption, delta runs
or active memory limit. It does not measure throughput or worker RSS.
The checkpoint read still holds its state guard during the digest pass.

Run from the repository root on macOS with an unused scratch directory.

```sh
set -eu
cargo build --locked --features server,packed-sql --example compare_value_memory
x="${CARGO_TARGET_DIR:-target}/debug/examples/compare_value_memory"
lab=$(mktemp -d)
trap 'rm -rf "$lab"' EXIT
"$x" "$lab/data" prepare
for profile in ordinary checkpoint; do
  for variant in copy stream stream copy; do
    echo "$profile-$variant"
    /usr/bin/time -l "$x" "$lab/data" "$profile-$variant" 2>"$lab/time"
    grep -E 'maximum resident|peak memory' "$lab/time"
  done
done
```
